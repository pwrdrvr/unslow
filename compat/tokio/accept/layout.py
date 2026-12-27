"""Change where the listener runs while preserving one() and measure() byte for byte."""
from hashlib import sha256
from pathlib import Path
import csv
import json
import subprocess
import sys

from run import ARMS, HERE, MODES, build, require, ticks, time_wait

N = 1024
STEPS = 10
SETUPS = (("tokio", "pool"), ("unslow", "pool"), ("unslow", "caller"),
          ("tokio", "caller"), ("unslow", "separate"))
COLS = len(SETUPS) * len(MODES) * 2


def source():
    body = (HERE / "accept.rs").read_text()

    def sub(old, new):
        nonlocal body
        require(body.count(old) == 1, f"expected one occurrence of {old!r}")
        body = body.replace(old, new)

    sub("async fn run(", """async fn run(
    caller: bool, occupants_pool: Option<&tokio::runtime::Handle>, """)
    sub("let handle = tokio::spawn(async move {", """let hold = async move {""")
    sub("""        });
        let worker = timeout""", """        };
        let handle = match occupants_pool {
            Some(pool) => pool.spawn(hold),
            None => tokio::spawn(hold),
        };
        let worker = timeout""")
    sub("assert!(!occupants.contains(&result.worker));", """assert_eq!(result.worker == root, caller);
    assert!(!occupants[1..].contains(&result.worker));""")
    sub("""    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .enable_all()
        .build()
        .unwrap();""", """    let layout = args[5].as_str();
    let caller = layout != "pool";
    let mut builder = match layout {
        "pool" => {
            let mut pool = tokio::runtime::Builder::new_multi_thread();
            pool.worker_threads(4);
            pool
        }
        "caller" => tokio::runtime::Builder::new_current_thread(),
        #[cfg(feature = "owner")]
        "separate" => {
            let mut io = tokio::runtime::Builder::new_current_thread();
            io.separate_driver(true);
            io
        }
        _ => panic!("layout"),
    };
    let rt = builder.enable_all().build().unwrap();
    assert_eq!(rt.metrics().num_workers(), if caller { 1 } else { 4 });
    let occupants = (caller && blocked != 0).then(|| {
        tokio::runtime::Builder::new_multi_thread().worker_threads(blocked).build().unwrap()
    });""")
    sub("run(mode, count, blocked, bind)", """run(caller, occupants.as_ref().map(|r| r.handle()), mode, count, blocked, bind)""")
    return body


def schedule():
    # Ten mirrored orders cover every position and both pair directions.
    for rep in range(STEPS):
        for j, mode in enumerate(MODES):
            for held in ((0, 3) if (rep + j) % 2 == 0 else (3, 0)):
                offset = rep // 2 + j + held
                order = [(offset + k) % 5 for k in (0, 1, 4, 2, 3)]
                for position, choice in enumerate(order if rep % 2 == 0 else order[::-1]):
                    arm, layout = SETUPS[choice]
                    yield rep, held, mode, position, arm, layout


def setup(runtime, out):
    path = out.with_suffix(".rs")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source())
    build(runtime, out, path, label_owner=True)
    limit = Path("/proc/sys/net/ipv4/tcp_max_tw_buckets").read_text()
    (out / "tw_limit").write_text(limit)


def block(runtime, out, index):
    require(index in range(STEPS), "unknown block")
    meta = json.loads((out / "build.json").read_text())
    program = source().encode() + (runtime / "examples/shared/usage.rs").read_bytes()
    require(sha256(program).hexdigest() == meta["source"], "program changed")
    for arm in ARMS:
        digest = sha256((out / arm / "accept").read_bytes()).hexdigest()
        require(digest == meta["engine"][arm], "build changed")
    limit = int(Path("/proc/sys/net/ipv4/tcp_max_tw_buckets").read_text())
    require(limit == int((out / "tw_limit").read_text()), "different host limit")
    before = time_wait()
    print("initial", before, "limit", limit, flush=True)
    require(before < limit // 10 and before + COLS * (N + 64) < limit * 9 // 10, "headroom")
    done = 0
    with (out / f"run-{index}.jsonl").open("x") as f:
        for seq, (rep, held, mode, pos, arm, layout) in enumerate(schedule()):
            if rep != index:
                continue
            tw = time_wait()
            require(tw < limit * 9 // 10, "socket pressure")
            start = ticks()
            args = [out / arm / "accept", mode, str(N), str(held), str(1000 + seq), layout]
            text = subprocess.check_output(args, text=True, timeout=25)
            stop = ticks()
            row, = csv.DictReader(text.splitlines())
            data = {k: (v if k == "mode" else int(v)) for k, v in row.items()}
            require((data["mode"], data["count"], data["held"]) == (mode, N, held), "arguments")
            data.update(arm=arm, position=pos, rep=rep, seq=seq, layout=layout, source=meta["source"],
                        binary=meta["engine"][arm], tw_before=tw, tw_after=time_wait(),
                        ticks=stop[1] - start[1], steal=stop[0] - start[0])
            print(json.dumps(data, sort_keys=True), file=f, flush=True)
            require(data["tw_after"] < limit * 9 // 10, "socket pressure")
            done += 1
    require(done == COLS, "partial block")
    print("checked", done * N, "final", time_wait())


if __name__ == "__main__":
    runtime, out = (Path(x).resolve() for x in sys.argv[1:3])
    if sys.argv[3] == "build":
        setup(runtime, out)
    else:
        block(runtime, out, int(sys.argv[3]))
