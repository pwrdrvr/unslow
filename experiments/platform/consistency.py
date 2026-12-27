"""Compare verdicts at the same settings. No timing is pooled between guests."""
from itertools import product

import audit_runs as audit

HOSTS = ("intel", "amd", "arm")


def settings():
    for mode, case, n, (before, after) in product(
        ("pinned", "open"), audit.bench.PROFILES, audit.results.BUDGETS, audit.COMPARE
    ):
        yield mode, case, n, before, after


def detail():
    for host in HOSTS:
        yield from audit.analyze(audit.HERE / "results" / host, host, "details")


def align(records):
    by_key = {}
    for r in records:
        k = r["placement"], r["case"], r["cpus"], r["reference"], r["engine"]
        cells = by_key.setdefault(k, {})
        audit.require(r["host"] in HOSTS and r["host"] not in cells, "unexpected host or duplicate")
        audit.require(r["verdict"] in ("win", "other", "loss"), "invalid verdict")
        audit.require(all(0 <= r[field] <= 6 for field in ("repeats", "omissions")), "bad tally")
        cells[r["host"]] = r
    audit.require(set(by_key) == set(settings()), "unmatched setting")
    for key in settings():
        cells = by_key[key]
        audit.require(cells.keys() == set(HOSTS), "incomplete comparison")
        mode, case, n, before, after = key
        out = dict(placement=mode, case=case, cpus=n, reference=before, engine=after)
        for h in HOSTS:
            out[h] = cells[h]["verdict"]
        same = len(set(out[h] for h in HOSTS)) == 1
        out["common"] = out[HOSTS[0]] if same else "mixed"
        out["stable"] = int(same and all(r["omissions"] == 6 for r in cells.values()))
        out["unanimous"] = int(same and all(r["repeats"] == 6 for r in cells.values()))
        out["lower_cpu_higher_rate_all"] = int(all(r["favorable_cpu_rate"] for r in cells.values()))
        for h in HOSTS:
            r = cells[h]
            for field in ("repeats", "omissions", *(k + "_ratio" for k in audit.KEYS)):
                out[h + "_" + field] = r[field]
        yield out


if __name__ == "__main__":
    audit.table(align(detail()))
