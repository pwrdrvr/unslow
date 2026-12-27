"""Verify every forced order, including cancelled and same-pool controls."""
import csv
from itertools import product
from pathlib import Path
import sys


def expected(arm, n, case):
    cancelled = int(case == "Cancel")
    early = (case == "Last"
             or (arm == "remote" and case != "Local")
             or (arm == "owed" and case in ("Early", "Owned", "Cancel", "Local")))
    return ((1 if early else n) - cancelled, (n + 1) * (n + 2) // 2 - cancelled)


def check(root):
    runs = 0
    for arm in ("base", "owed", "remote"):
        cells = product((2, 7, 23, 31, 127, 1023),
                        ("Early", "Middle", "Last", "Owned", "Cancel", "Local", "Spawn"))
        with (root / f"{arm}.csv").open() as file:
            for row, (n, case) in zip(csv.DictReader(file), cells, strict=True):
                starts, answer = expected(arm, n, case)
                wanted = dict(siblings=n, when=case, starts=starts, answer=answer, repeats=100)
                if row != {k: str(v) for k, v in wanted.items()}:
                    raise ValueError((arm, row, wanted))
                runs += int(row["repeats"])
    return runs


def two(root):
    runs = 0
    for arm in ("base", "owed", "remote"):
        cells = product((2, 7, 23, 31, 127, 1023),
                        (False, True), ("Never", "Before", "After"))
        with (root / f"{arm}.csv").open() as file:
            for row, (n, last, cancel) in zip(csv.DictReader(file), cells, strict=True):
                first = (1 if arm == "remote" else n) if cancel == "Never" else ""
                if arm == "remote":
                    second = 1 if cancel == "Before" else n
                else:
                    second = 1 if arm == "owed" or last else n
                wanted = dict(siblings=n, last=str(last).lower(), cancel=cancel, first=first,
                              second=second, repeats=100)
                if row != {k: str(v) for k, v in wanted.items()}:
                    raise ValueError((arm, row, wanted))
                runs += int(row["repeats"])
    return runs


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent
    print(check(root / "order"), "one-observer and", two(root / "duo"),
          "two-observer schedules verified")
