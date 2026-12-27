"""Run three blocks at a time with the normal socket close and a checked TIME_WAIT budget."""
import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from run import HERE, ARMS, source_id, schedule, time_wait, ticks, require

COUNT = 1024
REPS = 24
SIZE = 3


def batch(root, out, block):
    require(block in range(0, REPS, SIZE), "start at a batch boundary")
    meta = json.loads((out / "build.json").read_text())
    require(source_id(HERE / "accept.rs", root / "examples/shared/usage.rs") == meta["source"],
            "application drift")
    for arm in ARMS:
        require(sha256((out / arm / "accept").read_bytes()).hexdigest() == meta["engine"][arm],
                "binary drift")
    limit = int(Path("/proc/sys/net/ipv4/tcp_max_tw_buckets").read_text())
    limit_file = out / "tw_limit"
    if not limit_file.exists():
        limit_file.write_text(f"{limit}\n")
    require(int(limit_file.read_text()) == limit, "changed socket cap")
    before = time_wait()
    print("TIME_WAIT", before, "limit", limit, flush=True)
    require(before < limit // 10 and before + SIZE * 16 * (COUNT + 64) < limit * 9 // 10,
            "allow earlier connections to expire before starting the batch")
    with (out / f"batch-{block}.jsonl").open("x") as f:
        for seq, (rep, held, mode, pos, arm) in enumerate(schedule(REPS)):
            if not block <= rep < block + SIZE:
                continue
            tw = time_wait()
            require(tw < limit * 9 // 10, "socket cap")
            start = ticks()
            cmd = [out / arm / "accept", mode, str(COUNT), str(held), str(seq)]
            result = subprocess.run(cmd, text=True, capture_output=True, timeout=25, check=False)
            stop = ticks()
            if result.returncode:
                print("EXIT", seq, arm, mode, held, result.returncode, result.stderr[-300:], flush=True)
                require(result.returncode == 101 and "Elapsed(())" in result.stderr, "unexpected failure")
                record = dict(mode=mode, held=held, count=COUNT, failed="deadline")
            else:
                row, = csv.DictReader(result.stdout.splitlines())
                record = {k: (v if k == "mode" else int(v)) for k, v in row.items()}
                require((record["mode"], record["held"], record["count"]) == (mode, held, COUNT),
                        "arguments")
            record.update(rep=rep, position=pos, arm=arm, source=meta["source"],
                          seq=seq, tw_before=tw, tw_after=time_wait(),
                          binary=meta["engine"][arm], steal=stop[0]-start[0], ticks=stop[1]-start[1])
            print(json.dumps(record, sort_keys=True), file=f, flush=True)
            require(max(record["tw_before"], record["tw_after"]) < limit * 9 // 10, "socket cap")
    print(SIZE * 16, "processes, ending TIME_WAIT", time_wait())


if __name__ == "__main__":
    batch(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]))
