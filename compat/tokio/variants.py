"""Build separate application variants. Never edit the original test inventory."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

from audit import ARMS, sha
from stage import HERE, stage


def replace_region(text, start, end, replacement):
    if text.count(start) != 1:
        raise ValueError(f"ambiguous edit at {start!r}")
    first = text.index(start)
    last = text.index(end, first)
    return text[:first] + replacement + text[last:]


def revised_probe(text):
    # Keep the calls, fixed work, timestamps and every per-item assertion.
    start = "            for j in 0..64 {\n                sleep.as_mut().reset(first"
    result = replace_region(text, start, "            samples.ns.push(", """
            crate::narrow::publish_earliest(
                sleep.as_mut(),
                (0..64).map(|j| first - Duration::from_millis(j)),
            );
""")
    result = replace_region(result, "                tokio::select! {\n                    biased;\n"
                            "                    _ = tokio::time::sleep(Duration::from_secs(30))",
                            "\n            }\n            samples.ns.push(", """
                let due = tokio::time::Instant::now() + Duration::from_secs(30);
                let item = crate::narrow::receive_before(&mut rx, due).await.expect("timeout");
                assert_eq!(item, Some(i * 64 + j));""")
    return result + '\n#[path = "narrow.rs"]\nmod narrow;\n'


def revised_context(text):
    result = replace_region(text, "    use tokio_util::context::TokioContext;", "\n",
                            "    #[allow(unused_imports)]\n    use tokio_util::context::RuntimeExt;")
    return replace_region(result, "            let handle = self.rt.handle().clone();",
                          "\n        }", "            self.inner.spawn_ok(self.rt.wrap(f));")


def prepare(source, tree, runtime):
    stage(source, tree, runtime)
    folder = tree / "source/benches/examples"
    shutil.copyfile(HERE / "narrow.rs", folder / "narrow.rs")
    (folder / "scheduler_narrow.rs").write_text(revised_probe((folder / "scheduler_probe.rs").read_text()))
    apps = tree / "source/examples"
    (apps / "enter.rs").write_text(revised_context((apps / "custom-executor.rs").read_text()))
    for arm in ARMS:
        with (tree / arm / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[[example]]\nname="scheduler_narrow"\n'
                           'path="../source/benches/examples/scheduler_narrow.rs"\n')
        with (tree / (arm + "-apps") / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[[example]]\nname="enter"\npath="../source/examples/enter.rs"\n')
        with (tree / (arm + "-tests") / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[[test]]\nname="wheel_owner"\n'
                           'path="../source/benches/scheduler/fixtures/wheel_owner.rs"\n')


def build(tree, cache):
    env = dict(os.environ, CARGO_INCREMENTAL="0", RUSTFLAGS="--cfg tokio_unstable",
               CARGO_TARGET_DIR=str(cache))
    for arm in ARMS:
        folder = tree / "bin" / arm
        folder.mkdir(parents=True, exist_ok=False)

        def cargo(command, group, *args):
            subprocess.run(["cargo", command, "--release", "--locked", "-p",
                            f"parity-{arm}{group}", *args], cwd=tree, env=env,
                           check=True, timeout=300)

        cargo("test", "", "--example", "scheduler_narrow")
        cargo("build", "-apps", "--example", "enter")
        out = cache / "release/examples"
        shutil.copy2(out / "enter", folder)
        result = subprocess.run([folder / "enter"], capture_output=True, check=True, timeout=10)
        if b"addr: " not in result.stdout:
            raise ValueError("foreign executor bind failed")
        cargo("build", "", "--example", "scheduler_probe", "--example", "scheduler_narrow")
        for mode in ("probe", "narrow"):
            shutil.copy2(out / f"scheduler_{mode}", folder / mode)
    digests = {str(p.relative_to(tree)): sha(p) for p in sorted(tree.glob("bin/*/*"))}
    for source in ("benches/examples/scheduler_narrow.rs", "benches/examples/narrow.rs",
                   "examples/enter.rs", "benches/examples/scheduler_probe.rs"):
        digests[source] = sha(tree / "source" / source)
    (tree / "variants.json").write_text(json.dumps(digests, sort_keys=True, indent=2) + "\n")


def wheel_owner(tree, cache):
    """Keep the experimental timer probe separate from the application checks."""
    env = dict(os.environ, CARGO_INCREMENTAL="0", RUSTFLAGS="--cfg tokio_unstable",
               CARGO_TARGET_DIR=str(cache))
    failed = False
    for arm in ARMS:
        cmd = ["cargo", "test", "--release", "--locked", "-p", f"parity-{arm}-tests",
               "--test", "wheel_owner", "--", "--test-threads=1"]
        with (tree / f"{arm}.wheel.log").open("x") as log:
            status = subprocess.run(cmd, cwd=tree, env=env, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=300).returncode
        print(arm, "wheel_owner", status)
        failed |= status != 0
    return int(failed)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("tree", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--runtime", type=Path, default=HERE.parents[1])
    p.add_argument("--prepare", action="store_true")
    p.add_argument("--wheel", action="store_true", help="separate check on a prepared variants tree")
    args = p.parse_args()
    target = args.tree.resolve()
    cache = args.cache.resolve() if args.cache else target / "target"
    if args.wheel:
        raise SystemExit(wheel_owner(target, cache))
    prepare(args.source.resolve(), target, args.runtime.resolve())
    if not args.prepare:
        build(target, cache)
