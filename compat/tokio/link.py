"""Link each executable separately from its counterpart and preserve its identity."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

from audit import ARMS, sha
from stage import sources

GROUPS = {
    "scheduler": ("", ("example", "bench")),
    "apps": ("-apps", ("example", "bin")),
}


def inventory(tree, arm, group):
    suffix, kinds = GROUPS[group]
    package = tree / (arm + suffix)
    manifest = tomllib.loads((package / "Cargo.toml").read_text())
    targets = {}
    for kind in kinds:
        for target in manifest[kind]:
            key = kind, target["name"]
            if key in targets:
                raise ValueError(f"duplicate {key}")
            src = (package / target["path"]).resolve()
            targets[key] = src.relative_to(tree / "source")
    return package, manifest["package"]["name"], targets


def record(tree, package, targets, log):
    binaries = {}
    failures = defaultdict(set)
    with log.open() as stream:
        for msg in map(json.loads, stream):
            if Path(msg.get("manifest_path", "")).parent != package:
                continue
            target = msg["target"]
            key = target["kind"][0], target["name"]
            if key not in targets:
                continue
            if Path(target["src_path"]).resolve() != tree / "source" / targets[key]:
                raise ValueError(f"inconsistent target source {key}")
            if msg["reason"] == "compiler-artifact" and msg.get("executable"):
                binary = Path(msg["executable"]).resolve()
                if key in binaries or not binary.is_relative_to(tree / "target"):
                    raise ValueError(f"unexpected binary {key}")
                binaries[key] = binary
            elif msg["reason"] == "compiler-message" and msg["message"]["level"] == "error":
                failures[key].add(msg["message"]["message"])
    missing = targets.keys() - binaries.keys() - failures.keys()
    if missing or binaries.keys() & failures.keys():
        raise ValueError(f"check build log for missing or ambiguous targets {sorted(missing)}")
    return binaries, failures


def link(tree, out, arm, group):
    package, name, targets = inventory(tree, arm, group)
    flags = ["--" + kind + ("es" if kind == "bench" else "s") for kind in GROUPS[group][1]]
    command = [
        "cargo", "build", "--locked", "--release", "-p", name, *flags,
        "--keep-going", "--message-format=json",
    ]
    log = out / f"{name}.jsonl"
    env = dict(os.environ, RUSTFLAGS="--cfg tokio_unstable", CARGO_INCREMENTAL="0")
    with log.open("x") as stdout, log.with_suffix(".log").open("x") as stderr:
        code = subprocess.run(command, cwd=tree, env=env, stdout=stdout, stderr=stderr).returncode
    binaries, failures = record(tree, package, targets, log)
    if bool(code) != bool(failures):
        raise ValueError(f"unexpected cargo status for {name}, inspect {log}")
    print(name, "linked", Counter(k for k, _ in binaries), "failed", sorted(failures), flush=True)
    for (kind, target), source in sorted(targets.items()):
        key = kind, target
        row = dict(arm=arm, group=group, kind=kind, target=target,
                   source=source.as_posix(), source_sha256=sha(tree / "source" / source))
        binary = binaries.get(key)
        if binary:
            output = out / arm / group / kind / target
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(binary, output)
            row.update(status="linked", binary_sha256=sha(output))
        else:
            row.update(status="compile_error", errors=sorted(failures[key]))
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--groups", nargs="+", choices=GROUPS, default=list(GROUPS))
    args = parser.parse_args()
    if len(set(args.groups)) != len(args.groups):
        parser.error("duplicate group")
    tree, out = args.tree.resolve(), args.out.resolve()
    list(sources(tree / "source"))
    out.mkdir(parents=True, exist_ok=False)
    failed = False
    with (out / "links.jsonl").open("x") as stream:
        for group in args.groups:
            if inventory(tree, "stock", group)[2] != inventory(tree, "owner", group)[2]:
                raise ValueError("different target sets")
            for arm in ARMS:
                for row in link(tree, out, arm, group):
                    print(json.dumps(row, sort_keys=True), file=stream, flush=True)
                    failed |= row["status"] != "linked"
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
