"""Repeat parked-caller controls with a standalone Cargo consumer."""

import argparse
from pathlib import Path

import plans
import replay
import score


def verify(folder, measure=False):
    expected = ["caller-check v0.1.0", "libc v0.2.192", "unslow v0.1.0"]
    for arm in plans.POLICIES:
        lines = (folder / (arm + ".txt")).read_text().splitlines()
        score.bench.require(lines == expected, "unexpected dependency")
    hashes = {}
    for line in (folder / "wait.sha256").read_text().splitlines():
        digest, path = line.split()
        score.bench.require(len(bytes.fromhex(digest)) == 32 and path not in hashes, "binary")
        hashes[path] = digest
    score.bench.require(
        set(hashes) == {"wait-" + arm for arm in plans.POLICIES} and len(set(hashes.values())) == 4,
        "standalone binary set",
    )
    if measure:
        score.bench.require(folder != score.HERE / "native", "use a fresh directory")
        replay.archive(folder, "wait", hashes)
    records = score.load(folder, "wait", hashes)
    result = score.table(score.report("wait", records))
    report = folder / "wait-pairs.csv"
    if measure:
        report.write_bytes(result)
    score.bench.require(report.read_bytes() == result, "standalone summary")
    print(
        len(records),
        "standalone processes",
        sum(int(r["jobs"]) for r in records),
        "jobs",
        sum(int(r["steal_ticks"]) for r in records),
        "steal ticks of",
        sum(int(r["host_ticks"]) for r in records),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=score.HERE / "native")
    parser.add_argument("--measure", action="store_true")
    args = parser.parse_args()
    verify(args.folder.resolve(), args.measure)
