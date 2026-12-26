"""Replay the original cross-host scheduler against the driver-context revision."""
import argparse
from pathlib import Path

import boundaries
import report
import run


def study():
    cases = boundaries.study(True)
    versions = {
        "before": "3a56fa565421b0c417a5ead5ee0b8b5f592a6f90",
        "after": "5ac68ac41cb508f8886e7cc4dbc556df8305876f",
    }
    # Use all seven standard profiles. Include both sides of the three
    # width boundaries and cheap, regular, mixed, expensive and stalled work.
    names = [*run.bench.PROFILES, "tiny32", "tiny128", "tiny513",
             "medium128", "medium129", "medium256", "medium257", "medium513",
             "medium768", "heavy32", "heavy128", "heavy129", "heavy513",
             "alternate32", "alternate129", "pause129"]
    return run.Study(versions, {k: cases.profiles[k] for k in names},
                     {k: cases.checksums[k] for k in names})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--summary", type=Path)
    action.add_argument("--trace", type=Path)
    parser.add_argument("--trial", type=int, choices=range(1, run.TRIALS + 1),
                        help="only collect the next complete trial, in order")
    args = parser.parse_args()
    if args.trial and not args.out:
        parser.error("--trial needs --out")
    selected = study()
    if args.trace:
        import trace
        trace.traces(args.trace, selected, {"chain", "fanout", "tiny128", "medium128",
                                            "heavy32", "heavy128", "heavy129", "skew"})
    else:
        if args.out:
            run.collect(args.out, selected, args.trial)
            if args.trial and args.trial < run.TRIALS:
                raise SystemExit(0)
        report.report(args.out or args.summary, selected)
