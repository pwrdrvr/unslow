"""Build clients outside the Unslow workspace so dev features cannot hide omissions."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

BASIC = """
async fn answer() {
    let rt = tokio::runtime::Handle::current();
    let id = rt.id();
    let parent = tokio::spawn(async move {
        let me = tokio::task::id();
        let child = tokio::spawn(async move {
            tokio::task::yield_now().await;
            assert_eq!(tokio::runtime::Handle::current().id(), id);
            assert_ne!(tokio::task::id(), me);
            40
        });
        child.await.unwrap() + 2
    });
    assert_eq!(parent.await.unwrap(), 42);
}
"""
SINGLE = BASIC + """
#[tokio::main(flavor = "current_thread")]
async fn main() {
    assert!(matches!(tokio::runtime::Handle::current().runtime_flavor(),
        tokio::runtime::RuntimeFlavor::CurrentThread));
    answer().await;
}
"""
POOL = BASIC + """
#[tokio::main(worker_threads = 2)]
async fn main() {
    let h = tokio::runtime::Handle::current();
    assert!(matches!(h.runtime_flavor(), tokio::runtime::RuntimeFlavor::MultiThread));
    assert_eq!(h.metrics().num_workers(), 2);
    answer().await;
    let n = tokio::spawn(async {
        let a = tokio::task::block_in_place(|| 17);
        a + tokio::task::spawn_blocking(|| 25).await.unwrap()
    });
    assert_eq!(n.await.unwrap(), 42);
}
"""
LOOP = """
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use std::time::Duration;

#[tokio::main(flavor = "current_thread")]
async fn main() {
    tokio::time::timeout(Duration::from_secs(3), async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (mut conn, _) = listener.accept().await.unwrap();
            let n = conn.read_u32().await.unwrap();
            conn.write_u32(tokio::spawn(async move { n + 1 }).await.unwrap()).await.unwrap();
        });
        let mut client = TcpStream::connect(addr).await.unwrap();
        client.write_u32(41).await.unwrap();
        assert_eq!(client.read_u32().await.unwrap(), 42);
        server.await.unwrap();
    }).await.unwrap();
}
"""
SERVICES = r"""
#[tokio::main(flavor = "current_thread")]
async fn main() -> std::io::Result<()> {
    let _input = tokio::io::stdin();
    let _output = tokio::io::stdout();
    let _error = tokio::io::stderr();
    let argv = std::env::current_exe()?;
    if std::env::args().nth(1).as_deref() == Some("child") {
        println!("ok");
        return Ok(());
    }
    #[cfg(unix)]
    let _sig = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::user_defined1())?;
    assert_eq!(tokio::fs::read("input").await?, b"ok");
    let child = tokio::process::Command::new(argv).arg("child").output().await?;
    assert!(child.status.success());
    assert_eq!(child.stdout, b"ok\n");
    Ok(())
}
"""
CASES = {
    "builder": ("rt", BASIC + """
fn main() {
    tokio::runtime::Builder::new_current_thread().build().unwrap().block_on(answer());
}
"""),
    "current": ("rt macros", SINGLE),
    "pool": ("rt-multi-thread macros", POOL),
    "timer_only": ("rt macros time", BASIC + """
#[tokio::main(flavor = "current_thread")]
async fn main() {
    use tokio::time::{Duration, sleep, timeout};
    timeout(Duration::from_secs(5), async {
        sleep(Duration::from_millis(1)).await;
        answer().await;
    }).await.unwrap();
}
"""),
    "socket_only": ("rt-multi-thread macros net", """
#[tokio::main(worker_threads = 2)]
async fn main() {
    let server = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = server.local_addr().unwrap();
    let reply = tokio::spawn(async move {
        let (conn, _) = server.accept().await.unwrap();
        assert_eq!(conn.local_addr().unwrap(), addr);
        42
    });
    let _client = tokio::net::TcpStream::connect(addr).await.unwrap();
    assert_eq!(reply.await.unwrap(), 42);
}
"""),
    "fs_only": ("rt-multi-thread macros fs", """
#[tokio::main(worker_threads = 2)]
async fn main() {
    let result = tokio::spawn(async { tokio::fs::read("input").await.unwrap() });
    assert_eq!(result.await.unwrap(), b"ok");
}
"""),
    "timer_pool": ("rt-multi-thread macros time", """
#[tokio::main(worker_threads = 2)]
async fn main() {
    let task = tokio::spawn(async {
        tokio::time::sleep(std::time::Duration::from_millis(1)).await;
        tokio::task::block_in_place(|| 42)
    });
    assert_eq!(task.await.unwrap(), 42);
}
"""),
    "loopback": ("rt macros net time io-util", LOOP),
    "services": ("rt macros fs process signal io-std", SERVICES),
    "full": ("full", POOL),
    "sync": ("sync", """
fn main() {
    let (send, mut recv) = tokio::sync::oneshot::channel();
    send.send(42).unwrap();
    assert_eq!(recv.try_recv().unwrap(), 42);
}
"""),
    "io": ("io-util", """
fn main() {
    let buf = tokio::io::BufReader::with_capacity(16, &b"ok"[..]);
    assert_eq!(buf.get_ref(), &b"ok");
}
"""),
    "macros": ("macros", """
use std::future::Future;
fn main() {
    let f = async { tokio::join!(async { 20 }, async { 22 }) };
    tokio::pin!(f);
    let mut cx = std::task::Context::from_waker(std::task::Waker::noop());
    assert_eq!(f.as_mut().poll(&mut cx), std::task::Poll::Ready((20, 22)));
}
"""),
    "test": ("rt macros", BASIC + """
#[tokio::test]
async fn test_current() { answer().await; }
"""),
    "paused": ("rt macros time test-util", BASIC + """
#[tokio::test(start_paused = true)]
async fn test_clock() {
    let start = tokio::time::Instant::now();
    tokio::time::sleep(std::time::Duration::from_secs(60)).await;
    assert!(start.elapsed() >= std::time::Duration::from_secs(60));
    answer().await;
}
"""),
    "no_multi": ("rt macros", """
#[tokio::main]
async fn main() {}
"""),
}
MISSING_MT = 'The default runtime flavor is `multi_thread`, but the `rt-multi-thread` feature is disabled.'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_features(name, role, active):
    flags = set(CASES[name][0].split())
    # Unslow's pre-existing test-util includes the original "tokio" adapter.
    legacy = role == "owner" and "test-util" in flags
    for flag in ("rt-multi-thread", "net", "time", "io-util"):
        expected = flag in flags or "full" in flags or legacy
        if flag == "net" and role == "owner" and flags & {"process", "signal"}:
            expected = True
        require((flag in active) == expected, (name, role, flag, sorted(active)))
    if name in ("sync", "io", "macros"):
        require("rt" not in active, "utility pulled in a runtime")
    else:
        require("rt" in active, "runtime missing")
    require(flags <= active, (name, role, "missing requested features", sorted(flags - active)))


def run(root, runtime, name, role):
    requested, body = CASES[name]
    dest = root / name / role
    dest.mkdir(exist_ok=False, parents=True)
    library = name in ("test", "paused")
    command = "test" if library else "run"
    if role == "stock":
        dep = 'version = "=1.55.0"'
    else:
        dep = 'package = "unslow", path = ' + json.dumps(os.path.relpath(runtime, dest))
    features = requested.split()
    manifest = f"""[package]
name = "features-{name}"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
tokio = {{ {dep}, default-features = false, features = {json.dumps(features)} }}

[workspace]
"""
    (dest / "Cargo.toml").write_text(manifest)
    (dest / "src").mkdir()
    (dest / "src" / ("lib.rs" if library else "main.rs")).write_text(body)
    (dest / "input").write_bytes(b"ok")
    shutil.copyfile(runtime / "Cargo.lock", dest / "Cargo.lock")
    env = dict(os.environ, CARGO_INCREMENTAL="0", CARGO_TARGET_DIR=str(root / "target"),
               CARGO_TERM_COLOR="never")
    for key in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(key, None)

    def cargo(*args):
        return subprocess.run(["cargo", *args], env=env, cwd=dest, capture_output=True,
                              text=True, timeout=120)

    # The new client changes the lockfile root. Keep the solution offline,
    # then require the locked registry packages from the runtime checkout.
    tree = cargo("tree", "--offline", "-e", "normal", "--prefix", "none",
                 "--format", "{p}|{f}")
    require(tree.returncode == 0, tree.stderr)

    def packages(path):
        return {(p["name"], p["version"], p["checksum"])
                for p in tomllib.loads(path.read_text())["package"] if "checksum" in p}

    require(packages(dest / "Cargo.lock") <= packages(runtime / "Cargo.lock"), "lock drift")
    (dest / "tree.txt").write_text(tree.stdout)
    rows = [s.split("|", 1)[1] for s in tree.stdout.splitlines() if s.startswith("tokio v1.55.0|")]
    require(len(rows) == 1, tree.stdout)
    active = set(rows[0].split(","))
    check_features(name, role, active)
    negative = name == "no_multi"
    job = cargo("check" if negative else command, "--frozen", "--quiet", *(["--lib"] if library else []))
    (dest / "log").write_text(job.stdout + job.stderr)
    if negative:
        require(job.returncode != 0 and MISSING_MT in job.stderr, job.stderr or "compiled")
    else:
        require(job.returncode == 0, job.stderr + job.stdout)
        if library:
            require("1 passed" in job.stdout, "test count")
    return dict(case=name, role=role, requested=features, stock_features=sorted(active),
                source=sha256(body.encode()).hexdigest(),
                result="rejected_missing_multi" if negative else "tested" if library else "ran")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(exist_ok=False, parents=True)
    with (root / "results.jsonl").open("x") as f:
        for name in CASES:
            for role in ("stock", "owner"):
                row = run(root, args.runtime.resolve(), name, role)
                print(json.dumps(row, sort_keys=True), file=f, flush=True)
                print(role, name, row["result"], flush=True)


if __name__ == "__main__":
    main()
