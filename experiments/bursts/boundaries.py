#!/usr/bin/env python3
"""Run the width, cost and blocked-poll checks on the original and adaptive policy."""
import argparse
from pathlib import Path

import report
import run


def study():
    versions = {
        "before": "8ee527d13ee0926f9bf3de7b4db46e02208e2331",
        "after": "5284680a6598fc154cdeceeb23832a4c813dadcb",
    }
    profiles = dict(run.bench.PROFILES)
    checks = dict(run.bench.CHECKSUMS)
    edges = (128, 129, 256, 257, 512, 513)
    for kind, widths, jobs, rounds, checksum in [
        ("tiny", (32, *edges), 65536, 16, run.CHECKS["tiny32"]),
        # The standard skew workload already covers medium512.
        ("medium", (128, 129, 256, 257, 513, 768), 65536, 1024, run.CHECKS["skew"]),
        ("heavy", (32, 49, *edges, 768), 4096, 18000, run.CHECKS["heavy32"]),
        ("alternate", (32, *edges), 8192, 18000, run.CHECKS["alternate32"]),
        ("pause", (128, 129, 512, 513), 4096, 16, 40024037673001694),
    ]:
        for width in widths:
            key = kind + str(width)
            profiles[key] = ("fanout", jobs, 1, width, rounds)
            checks[key] = checksum
    return run.Study(versions, profiles, checks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--summary", type=Path)
    action.add_argument("--trace", type=Path)
    parser.add_argument("--trial", type=int, choices=range(1, run.TRIALS+1),
                        help="run just the next complete trial in order, checking the earlier rows")
    args = parser.parse_args()
    if args.trace:
        import trace
        trace.traces(args.trace, study(),
                     {"tiny128", "medium128", "heavy128", "heavy129", "heavy512", "heavy513"})
        raise SystemExit(0)
    if args.out:
        run.collect(args.out, study(), args.trial)
        if args.trial and args.trial < run.TRIALS:
            raise SystemExit(0)
    report.report(args.out or args.summary, study())
