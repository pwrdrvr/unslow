"""Check primary connection counts and same-block direction on one 32-vCPU host."""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path

import report
import run
import screen
from wide import client, confirm, placement, plan, proxy_width, replay, runner, upstream, width

FOLLOWUP = ("placement", "width", "proxy", "upstream", "actual", "proxy-width")


def followup(root, stages):
    for stage in stages:
        if stage in ("placement", "width"):
            with gzip.open(root / f"{stage}.jsonl.gz", "rt") as stream:
                yield from width.read(
                    stream, (placement if stage == "placement" else width).cases()
                )
        elif stage == "proxy":
            for seed in plan.SEEDS:
                with gzip.open(root / f"proxy-{seed}.jsonl.gz", "rt") as stream:
                    yield from runner.read(stream, "proxy", seed)
        elif stage == "actual":
            programs = client.identities(root / "identity.json")
            for seed in client.SEEDS:
                with gzip.open(root / f"actual-{seed}.jsonl.gz", "rt") as stream:
                    for line, spec in zip(stream, client.cases(seed), strict=True):
                        row = json.loads(line)
                        client.validate(row, spec, programs)
                        yield row
        else:
            run.require(stage in ("upstream", "proxy-width"), "unknown stage")
            schedule = upstream.cases if stage == "upstream" else proxy_width.cases
            yield from upstream.read(root / (stage + ".jsonl.gz"), schedule())


def primary(root, proxy):
    for seed in plan.SEEDS:
        for stage in ("traffic", "server", "client") + (("proxy",) if proxy else ()):
            with gzip.open(root / f"{stage}-{seed}.jsonl.gz", "rt") as stream:
                rows = runner.read(stream, stage, seed)
                yield from rows
    yield from confirm.verify(root)


def sockets(rows):
    groups = defaultdict(list)
    for row in rows:
        s = row["spec"]
        proxy = s.get("stage") == "proxy"
        arm = s.get("arm", s.get("variant"))
        panel = s["panel"]
        if proxy:
            policy = row["web"].get("policy", "shared")
            if s["seed"] in proxy_width.SEEDS:
                arm += str(s["width"])
            target = row["catalog"]
            run.require(row["lanes"] == s["lanes"], "client lane count")
        else:
            policy = "direct"
            target = row["web"]
            run.require(target["connections"] == s["lanes"], "accepted count")
        run.socket_counts(target)
        run.require(target["calls"] == s["jobs"] + row["load"]["warm"], "socket calls")
        groups[s["seed"], panel, s["case"], arm, policy].append((row, target))
    for (seed, panel, case, arm, policy), block in sorted(groups.items()):
        rows, targets = zip(*block)
        have = [("min_calls" in e) for e in targets]
        run.require(all(have) or not any(have), "partial socket summaries")
        yield dict(
            seed=seed,
            panel=panel,
            case=case,
            arm=arm,
            policy=policy,
            trials=len(block),
            replies=sum(r["spec"]["jobs"] for r in rows),
            warm=sum(r["load"]["warm"] for r in rows),
            client_lanes=sum(r["spec"]["lanes"] for r in rows),
            accepted=sum(e["connections"] for e in targets),
            min_accepted=min(e["connections"] for e in targets),
            max_accepted=max(e["connections"] for e in targets),
            price_connections=sum(
                r["catalog"]["connections"] for r in rows if policy == "direct" and r["catalog"]
            ),
            min_calls=min(e["min_calls"] for e in targets) if all(have) else "",
            max_calls=max(e["max_calls"] for e in targets) if all(have) else "",
            at_most_one_call=sum(e["at_most_one_call"] for e in targets) if all(have) else "",
            timed_origin_opens=sum(r["web"]["timed_opens"] for r in rows)
            if policy != "direct" and all("timed_opens" in r["web"] for r in rows)
            else "",
        )


def directions(rows):
    # Keep the two seeds separate. Check co-occurrence instead of
    # inferring that marginal counts of favorable pairs overlap.
    parts = defaultdict(list)
    for row in rows:
        s = row["spec"]
        parts[s["seed"], s["stage"]].append(row)
    long_pairs = confirm.grouping([r for r in rows if r["spec"]["seed"] not in plan.SEEDS])
    for (seed, stage), part in sorted(parts.items()):
        groups = (
            replay.grouped(part)
            if seed in plan.SEEDS
            else {k: v for k, v in long_pairs.items() if k[0] == str(seed)}
        )
        for (panel, case, before, after), pairs in groups.items():
            if seed not in plan.SEEDS:
                panel = "long"
            run.require(len(pairs) == 8, "incomplete group")
            changes = []
            for a, b in pairs:
                t, u = report.costs(a), report.costs(b)
                changes.append(tuple(u[k] / t[k] for k in screen.FIELDS))
            fixed = panel == "pace32"
            yield dict(
                seed=seed,
                stage=stage,
                panel=panel,
                case=case,
                before=before,
                after=after,
                pairs=len(changes),
                cpu_down=sum(c < 1 for c, _, _, _ in changes),
                rate_up=sum(r > 1 for _, r, _, _ in changes),
                p99_down=sum(p < 1 for _, _, p, _ in changes),
                p999_down=sum(x < 1 for _, _, _, x in changes),
                cpu_rate_p99=sum(c < 1 and r > 1 and p < 1 for c, r, p, _ in changes)
                if not fixed
                else "",
                all_four=sum(c < 1 and r > 1 and p < 1 and x < 1 for c, r, p, x in changes)
                if not fixed
                else "",
                pass_limits=sum(screen.verdict(change) == "win" for change in changes)
                if not fixed
                else "",
            )


def save(root, rows, check, prefix=""):
    programs = {}
    for row in rows:
        run.require(row["machine"] == rows[0]["machine"], "host changed")
        for name, digest in row["binaries"].items():
            if name == "peer":
                name = "application"
            if name == "oha" and "variant" in row["spec"]:
                name += "-" + row["spec"]["variant"]
            run.require(programs.setdefault(name, digest) == digest, "binary changed")
        if prefix:
            is_proxy = row["spec"].get("stage") == "proxy"
            run.require(
                "min_calls" in row["catalog" if is_proxy else "web"], "missing socket summary"
            )
    data = list(sockets(rows))
    outputs = [("sockets", data)]
    if not prefix:
        outputs.append(("directions", list(directions(rows))))
    for name, values in outputs:
        path = root / f"{prefix}{name}.csv"
        body = report.table(values).encode()
        if check or path.exists():
            run.require(path.read_bytes() == body, "changed " + str(path))
        else:
            with path.open("xb") as f:
                f.write(body)
    for policy in sorted({x["policy"] for x in data}):
        g = [x for x in data if x["policy"] == policy]
        print(
            root.name,
            policy,
            {
                k: sum(x[k] for x in g)
                for k in (
                    "trials",
                    "replies",
                    "warm",
                    "client_lanes",
                    "accepted",
                    "price_connections",
                )
            },
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--without-proxy", action="store_true")
    mode.add_argument("--followup", nargs="+", choices=FOLLOWUP)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    if args.followup:
        run.require(len(set(args.followup)) == len(args.followup), "duplicate stage")
        save(args.folder, list(followup(args.folder, args.followup)), args.check, "followup-")
    else:
        save(args.folder, list(primary(args.folder, not args.without_proxy)), args.check)
