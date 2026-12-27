"""Check the four-way application comparison and report per-setting paired changes."""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys

from compare import VARIANTS, plan
from report import read, require, SHA
from stage import HERE, REV, entries, sha

CASES = ["watchdog", "tighten"]
WIDTHS = [1, 4, 8]


def validate(rows, manifest, blocks):
    require(blocks > 0 and blocks % 4 == 0, "expected complete four-block cycles")
    probe = "benches/examples/scheduler_probe.rs"
    require(manifest[probe] == dict(entries())[probe], "unrecognized baseline source")
    require(manifest["benches/examples/narrow.rs"] == sha(HERE / "narrow.rs"),
            "unrecognized change")
    revised = manifest["benches/examples/scheduler_narrow.rs"]
    require(SHA.fullmatch(revised) and revised != manifest[probe], "missing application variant")
    hints = set()
    for arm, mode in VARIANTS:
        digest = manifest[f"bin/{arm}/{mode}"]
        require(SHA.fullmatch(digest) and digest not in hints, "different binaries required")
        hints.add(digest)
    grouped = defaultdict(dict)
    jobs = plan("edits", WIDTHS, CASES, blocks, 0, 8852)
    for (rep, n, case, arm, code, order), d in zip(jobs, rows, strict=True):
        variant = "base" if arm == "stock" else "candidate"
        require((d["rep"], d["n"], d["case"], d["variant"], d["flavor"], d["position"])
                == (rep, n, case, variant, code, order), "profile, repetition or order")
        require(d["source"] == REV and d["binary_sha256"] == manifest[f"bin/{arm}/{code}"],
                "source or binary")
        require(not d["no_lifo"] and d["event_interval"] == 61, "non-default control")
        require((d["rounds"], d["ops"], d["samples"], d["secondary"]) == (12000, 768000, 12000, 0)
                and len(d["workers"]) == n, "different work or topology")
        require(0 <= d["steal_ticks"] <= d["host_ticks"] and
                all(math.isfinite(d[k]) and d[k] >= 0 for k in
                    ("vol", "invol", "user", "sys")), "accounting")
        require(0 < d["cpu_ns"] < math.inf and 0 < d["seconds"] < math.inf, "process timing")
        q = d["ns"]
        require(len(q) == 4 and 0 < q[0] <= d["p95_ns"] <= q[1] <= q[2] <= q[3] < math.inf,
                "batch latency")
        grouped[case, n, arm, code][rep] = d
    return grouped


def measures(d):
    return dict(cpu_ns_op=d["cpu_ns"] / d["ops"], wall_ns_op=d["seconds"] * 1e9 / d["ops"],
                p99_batch_ns=d["ns"][1], p999_batch_ns=d["ns"][2],
                process_cpu_ns_op=(d["user"] + d["sys"]) * 1e9 / d["ops"],
                system_us=d["sys"] * 1e6, switches=d["vol"] + d["invol"])


def summarize(grouped):
    for case in CASES:
        for n in WIDTHS:
            for arm in ("stock", "owner"):
                a = grouped[case, n, arm, "probe"]
                b = grouped[case, n, arm, "narrow"]
                require(a.keys() == b.keys() and a, "paired jobs")
                for metric in measures(a[0]):
                    av = [measures(a[r])[metric] for r in sorted(a)]
                    bv = [measures(b[r])[metric] for r in sorted(a)]
                    ratios = [y / x for x, y in zip(av, bv) if x]
                    yield dict(case=case, workers=n, arm=arm, metric=metric, pairs=len(av),
                               before=round(median(av), 4), after=round(median(bv), 4),
                               reduced=sum(y < x for x, y in zip(av, bv)),
                               ratio=round(median(ratios), 5) if len(ratios) == len(av) else "",
                               minimum=round(min(ratios), 5) if len(ratios) == len(av) else "",
                               maximum=round(max(ratios), 5) if len(ratios) == len(av) else "")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("manifest", type=Path)
    p.add_argument("--blocks", type=int, default=8)
    args = p.parse_args()
    data = validate(read(args.data), json.loads(args.manifest.read_text()), args.blocks)
    rows = list(summarize(data))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
