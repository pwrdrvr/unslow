"""Replay the ten cases in the original M2 table under both entry policies."""
import argparse
import csv
import io
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from report import summarize  # noqa: E402
from run import digest, read, require  # noqa: E402

DATA = HERE / "m2-kernel12.jsonl"


def compare():
    history = ROOT / "history/rayon-m2.csv"
    require(digest(history) == "2547698c080ca9db8fd5e2b7a7aa88c721ccc0d0513ddfa141d3889c3ac80632",
            "historical reference changed")
    reference = list(csv.DictReader(history.read_text().splitlines()))
    expected = {r["case"] for r in reference}
    require((HERE / "SHA256SUMS").read_text().strip() == digest(DATA) + "  " + DATA.name, "file digest")
    h, b = read(DATA)
    require(h["host"].get("machdep.cpu.brand_string") == "Apple M2 Max", "machine")
    require(h["build"]["revision_at_build"] == "2d106fe613289f4937609cdb36e538a660069a82",
            "unmatched runtime")
    plan = h["plan"]
    require(plan["workers"] == [12] and plan["blocks"] == 8 and plan["scale"] == 1
            and plan["seed"] == 261229 and plan["arms"] == ["rayon", "session", "os"]
            and not plan["smoke"], "wrong plan")
    require(len(b) == 104 and sum(len(g["rows"]) for g in b) == 184, "missing cases")
    rows = {(r["case"], r["arm"]): r for r in summarize(h, b)}
    require({case for case, arm in rows} == expected, "history and fresh plan disagree")
    for historical in sorted(reference, key=lambda r: -float(r["sys_pct"])):
        case = historical["case"]
        if (case, "os") in rows:
            continue
        base = rows[case, "rayon"]
        test = rows[case, "session"]
        require(base["ops"] == test["ops"], "work mismatch")
        row = dict(case=case, ops=base["ops"], historical_kernel_pct=historical["sys_pct"],
                   historical_cpu_us=historical["cpu_us"])
        for arm, result in (("base", base), ("session", test)):
            for name in ("cpu", "user", "system", "wall", "p50", "p99", "mach_calls", "unix_calls",
                         "switches", "kernel"):
                row[arm + "_" + name] = result[name]
        for metric in ("cpu", "wall", "p50", "p99", "system", "switches", "mach_calls", "unix_calls"):
            for field in ("delta", "lo", "hi", "first", "last", "decision"):
                key = metric + "_" + field
                row[key] = test.get(key)
        row["verdict"] = test["verdict"]
        yield row


def controls():
    _, b = read(DATA)
    for batch in b:
        if batch["job"]["suite"] == "control":
            r, = batch["rows"]
            require(r["ops"] == 200_000, "wrong control")
            require(r["mach_calls"] >= r["ops"] if r["case"] == "yield-only"
                    else r["mach_calls"] < 10, "wrong Mach call count")
            require(r["unix_calls"] >= r["ops"] if r["case"] == "bsd-only"
                    else r["unix_calls"] < 10, "wrong Unix call count")
            yield dict(block=batch["job"]["block"], **{k: r[k] for k in
                       ("case", "ops", "user_us", "sys_us", "mach_calls", "unix_calls", "switches")})


def csv_text(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for name, probe, count in (("paired.csv", compare, 10), ("controls.csv", controls, 24)):
        path = HERE / name
        rows = list(probe())
        require(len(rows) == count, name)
        data = csv_text(rows)
        if args.check:
            require(path.read_text() == data, f"unexpected values in {name}")
        else:
            path.write_text(data)
    print("Validated all 10 paired cases and 24 control windows")


if __name__ == "__main__":
    main()
