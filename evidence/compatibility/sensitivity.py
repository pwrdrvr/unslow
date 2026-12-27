"""Pair by trial. Exclude the entire three-engine order in the secondary view."""
from collections import defaultdict
import csv
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import results


def summary(rows):
    results.check(rows)
    groups = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        ticks = int(row["host_ticks"])
        steal = int(row["steal_ticks"])
        if not 0 <= steal <= ticks or not ticks:
            raise ValueError("missing host accounting")
        groups[row["profile"], int(row["budget"])][int(row["trial"])][row["engine"]] = row
    for (profile, budget), group in groups.items():
        for label, keep in (("all", list(group.values())),
                            ("zero", [p for p in group.values()
                                      if not any(int(r["steal_ticks"]) for r in p.values())])):
            if not keep:
                raise ValueError(f"no {label} triples at {profile}/{budget}")
            for candidate in ("unslow1", "unslow4"):
                both = dict(profile=profile, budget=budget, selection=label,
                            engine=candidate, triples=len(keep))
                win = [True] * len(keep)
                favorable = True
                for key in ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns"):
                    a = [float(p["tokio"][key]) for p in keep]
                    b = [float(p[candidate][key]) for p in keep]
                    sign = 1 if key == "jobs_sec" else -1
                    ratio = median(b) / median(a)
                    favorable &= (ratio - 1) * sign > 0
                    win = [w and (y - x) * sign > 0 for w, x, y in zip(win, a, b)]
                    both[key + "_ratio"] = round(ratio, 6)
                    if key != "cpu_ns_job":
                        label2 = {"jobs_sec": "cpu_rate", "p99_ns": "add_p99",
                                  "p999_ns": "add_p999"}[key]
                        both[label2 + "_medians"] = int(favorable)
                        both[label2 + "_pairs"] = sum(win)
                yield both


if __name__ == "__main__":
    with Path(__file__).with_name("timing.csv").open() as stream:
        data = list(summary(list(csv.DictReader(stream))))
    writer = csv.DictWriter(sys.stdout, fieldnames=data[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)
