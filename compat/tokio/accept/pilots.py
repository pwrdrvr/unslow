"""Replay the two failed attempts and two independent socket diagnostics."""
from hashlib import sha256
import json
import re
from statistics import median

import observe
import ports
from replay import read
from run import HERE, ARMS, pilot_source, require, schedule


def inputs(key, text):
    root = HERE / "pilots"
    program = text.encode() + (HERE.parents[2] / "examples/shared/usage.rs").read_bytes()
    build = json.loads((root / f"{key}.json").read_text())
    require(sha256(program).hexdigest() == build["source"], "diagnostic input drift")
    codes = build["engine"]
    require(set(codes) == set(ARMS) and len(set(codes.values())) == 2 and
            all(re.fullmatch("[0-9a-f]{64}", digest) for digest in codes.values()), "executables")
    return build, read(root / f"{key}.jsonl.gz")


def attempt(key, body, stop, next_job):
    meta, rows = inputs(key, body)
    require(len(rows) == stop, "wrong partial length")
    plan = list(schedule(24))
    for seq, (row, job) in enumerate(zip(rows, plan[:stop], strict=True)):
        require(tuple(row[k] for k in ("rep", "held", "mode", "position", "arm")) == job, "job")
        require(row["count"] == 2048 and row["source"] == meta["source"]
                and row["binary"] == meta["engine"][row["arm"]], "wrong build")
        require(row["wall_ns"] >= row["max_ns"] >= row["p50_ns"] > 0, "clock")
        if key == "fresh-partial":
            require(row["seq"] == seq, "address sequence")
    require(plan[stop] == next_job, "next attempted command")
    if key == "fresh-partial":
        require(meta == json.loads((HERE / "build.json").read_text()), "different bounded build")
        require(rows[-1]["tw_after"] == 65536, "prior socket pressure")
    # check_output stopped on nonzero exit. No completion row exists for this launch.
    print(key, "completed", len(rows), "next scheduled", next_job)


def progress():
    _, rows = inputs("progress", observe.source())
    for row, job in zip(rows, schedule(4), strict=True):
        require(tuple(row[k] for k in ("rep", "held", "mode", "position", "arm")) == job, "job")
        require(row["count"] == 256 and row["deadline_ms"] == 750, "deadline")
        require(row["missed"] == 0 and row["complete"] == row["at"] == row["later"]
                == (256 + 64) * 16 + 8, "completion")
    print("Progress checks", len(rows), "first and last eight medians (us)",
          *(median(r["check_us"] for r in subset) for subset in (rows[:8], rows[-8:])))


def comparison():
    _, rows = inputs("ports", ports.diagnostic())
    for seq, (row, job) in enumerate(zip(rows, ports.plan(24), strict=True)):
        require(row["seq"] == seq and (row["rep"], row["route"], row["arm"]) == job, "order")
        require(row["count"] == 256 and row["held"] == 3 and row["status"] == 0, "completion")
        require(0 < row["connect_ns"] + row["bind_ns"] <= row["wall_ns"], "bind and connect")
        require(row["switches"] == row["voluntary"] + row["involuntary"], "switches")
    print("Ports", len(rows), "TIME_WAIT", rows[0]["before"], "through", rows[-1]["after"])
    for first in range(0, 24, 8):
        print("Blocks", first, "through", first + 7, "median bind/connect/system/elapsed us per job")
        for route in ports.TREATMENTS:
            for arm in ARMS:
                group = [r for r in rows if first <= r["rep"] < first + 8 and
                         r["route"] == route and r["arm"] == arm]
                require(len(group) == 8, "route count")
                print(route, arm, *(round(median(r[key] / r["count"] / scale for r in group), 3)
                                    for key, scale in (("bind_ns", 1000), ("connect_ns", 1000),
                                                       ("sys_us", 1), ("wall_ns", 1000))))


def main():
    attempt("partial", pilot_source(), 10, (0, 3, "notify", 0, "tokio"))
    attempt("fresh-partial", (HERE / "accept.rs").read_text(), 102, (6, 0, "connect", 0, "unslow"))
    progress()
    comparison()


if __name__ == "__main__":
    main()
