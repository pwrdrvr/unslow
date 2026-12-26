"""Validate the paired measurements and regenerate the ownership tables."""

import argparse
import csv
import io
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from report import summarize  # noqa: E402
from run import digest, read, require  # noqa: E402

REVISION = "2d106fe613289f4937609cdb36e538a660069a82"
SERIES = {"session-long": (12, 36, 72), "bridge-long": (12, 48, 288), "pair4": (8, 128, 448)}
METRICS = ["cpu", "wall", "p50", "p99", "second_p50", "second_p99",
           "switches", "mach_calls", "unix_calls", "system"]
DETAIL = ["delta", "lo", "hi", "wins", "first", "last", "decision"]


def studies():
    manifest = {}
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        sha, name = line.split()
        require(name not in manifest, "duplicate file")
        manifest[name] = sha
    paths = sorted((HERE / "raw").glob("*.jsonl"))
    require(paths and {str(p.relative_to(HERE)) for p in paths} == set(manifest), "file list")
    plans, hosts, sources = {}, {}, None
    for path in paths:
        require(manifest[str(path.relative_to(HERE))] == digest(path), path.name)
        machine, series = path.stem.split("-", 1)
        h, bundles = read(path)
        plan, build = h["plan"], h["build"]
        require(not plan["smoke"] and plan["workers"] == [4], "wrong plan")
        require((plan["blocks"], len(bundles), sum(len(b["rows"]) for b in bundles))
                == SERIES[series], "size of run")
        require(build["revision_at_build"] == REVISION and build["rustc"].startswith("rustc 1.97.1 "),
                "different baseline")
        seed, scale = {"pair4": (261226, .12), "session-long": (261227, 12),
                       "bridge-long": (261227, 2)}[series]
        require((plan["seed"], plan["scale"]) == (seed, scale), "changed seed or scale")
        require(h["host"]["os"] == {"linux": "Linux", "m2": "Darwin"}[machine], "host")
        require(plans.setdefault(series, plan) == plan, "different paired plan")
        require(hosts.setdefault(machine, (h["host"], build)) == (h["host"], build),
                "different program or host within a series")
        fingerprint = (build["source"], h["runner"], build["rustflags"])
        if sources is None:
            sources = fingerprint
        require(sources == fingerprint, "different sources or runner")
        yield machine, series, h, bundles
    require(set(hosts) == {"linux", "m2"} and len(paths) == len(hosts) * len(SERIES),
            "missing host or series")


def compare():
    for machine, series, h, bundles in studies():
        for basis in ("placement", "executor"):
            results = list(summarize(h, bundles, basis))
            lookup = {(r["suite"], r["case"], r["arm"]): r for r in results}
            for r in results:
                if r["verdict"] in ("reference", "no reference"):
                    continue
                if basis == "executor" and r["suite"] == "rayon":
                    continue
                ref = lookup[r["suite"], r["case"], r["base"]]
                yield dict(machine=machine, series=series, basis=basis, **r), ref


def csv_text(rows):
    out = io.StringIO()
    keys = ("machine series basis suite case workers arm base blocks ops min_samples "
            "thin_tail verdict").split()
    keys += [k for m in METRICS for k in ["base_" + m, m] + [m + "_" + d for d in DETAIL]]
    writer = csv.DictWriter(out, keys, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for r, ref in rows:
        writer.writerow({**r, **{"base_" + m: ref.get(m) for m in METRICS}})
    return out.getvalue()


def span(r, k):
    return f"{r[k+'_delta']:+.1f} [{r[k+'_lo']:+.1f}, {r[k+'_hi']:+.1f}]"


def markdown(rows):
    lines = [
        "# Four-worker confirmations", "",
        "Each entry is a paired median percentage change in cost. Negative is better.",
        "Brackets give per-metric sign intervals with at least 95% coverage under",
        "independent blocks. Each comparison has 12 blocks. The screen includes",
        "p50 and both distributions. See [the protocol](../../README.md#reading-a-report)",
        "and [the full data](comparisons.csv) for thresholds, orders and absolute costs.",
        "Bimodal has only 64 heavy observations per process. Treat its heavy p99 as",
        "diagnostic. Its elapsed cost includes all eight streams.", "",
        "The [eight-block exploratory runs](comparisons.csv) are separate.", "",
    ]
    for machine in sorted({r["machine"] for r, _ in rows}):
        lines += ["## " + {"linux": "AMD EPYC on Linux", "m2": "M2 Max on macOS"}[machine], ""]
        for series, basis, heading in [
                ("session-long", "placement", "Same Rayon pool, one outer install"),
                ("bridge-long", "placement", "Same executor, split the Rayon pool"),
                ("bridge-long", "executor", "Same Rayon placement, change the executor")]:
            lines += ["### " + heading, "",
                      "| Case | Reference → candidate | CPU % | Elapsed % | p99 % | Heavy p99 % | Screen |",
                      "| --- | --- | ---: | ---: | ---: | ---: | --- |"]
            for r, _ in rows:
                if (r["machine"], r["series"], r["basis"]) != (machine, series, basis):
                    continue
                heavy = f"{r['second_p99_delta']:+.1f}" if "second_p99_delta" in r else "—"
                lines.append(f"| {r['case']} | {r['base']} → {r['arm']} | {span(r, 'cpu')} | "
                             f"{span(r, 'wall')} | {r['p99_delta']:+.1f} | {heavy} | {r['verdict']} |")
            lines += [""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rows = list(compare())
    require(len(rows) == 158, "incomplete contrasts")
    for name, content in [("comparisons.csv", csv_text(rows)), ("tables.md", markdown(rows))]:
        path = HERE / name
        if args.check:
            require(path.read_text() == content, f"stale or changed file {name}")
        else:
            path.write_text(content)
    print(f"Validated {len(rows)} separate comparisons")


if __name__ == "__main__":
    main()
