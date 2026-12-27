"""Predict poll counts for the pinned, always-ready channel and timer loops."""
from collections import Counter
from pathlib import Path

from effects import CASES, check, costs, read, verify


def stops(credit, *, messages=64, rounds=3000):
    """Return (batch, completed receives) pairs, one task, one-based batches."""
    if credit < 1 or rounds < 1 or not 0 <= messages < credit:
        raise ValueError("expected at most one cooperative stop in a timed batch")
    result = {}
    # The application yields after recording every 32nd batch. A credit
    # consumed by a successful receive delays only the NEXT receive. At the
    # end of a stretch there is no next receive before a fresh outer poll.
    for first in range(0, rounds, 32):
        count = min(rounds - first, 32) * messages
        for completed in range(credit, count, credit):
            batch, offset = divmod(completed, messages)
            result[first + batch + 1] = offset
    return result


def predicted(case, arm):
    if case in ("refresh", "renew"):
        return 12 * (1 + 3000 // 32)
    if case != "frames":
        raise ValueError(case)
    credit = 127 if arm in ("driver", "both") else 128
    return 12 * (1 + 3000 // 32 + len(stops(credit)))


def check_runs(root):
    counts = Counter()
    codes = {}
    for group in CASES:
        paired = verify(read([root / (group + ".jsonl.gz")]), group, codes)
        for (case, _), trials in paired.items():
            if case not in ("frames", "refresh", "renew"):
                continue
            for runs in trials.values():
                for arm, row in runs.items():
                    check(costs(row)["polls"] == predicted(case, arm), "unexpected poll count")
                    counts[case] += 1
    return dict(counts)


if __name__ == "__main__":
    print(check_runs(Path(__file__).parent / "raw"))
    original, fixed = stops(128), stops(127)
    print("Predicted batch samples interrupted", 12 * len(original), 12 * len(fixed))
    print("Predicted changes in stop status", 12 * len(original.keys() ^ fixed.keys()))
