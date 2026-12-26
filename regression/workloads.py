"""Fixed work and count oracles. See SOURCES.md for the original matrices."""
from math import ceil

# Stock Tokio probe. Keep original rounds for full-length reproductions.
PROBE = {
    "ping": 2_000_000, "chain": 600_000, "lanes": 200_000, "uds": 10_000,
    "tcp": 10_000, "local": 30_000, "cpu": 1000, "mixed": 5000,
    "burst": 400, "tiny": 100_000, "tree": 10_000, "cancel": 10_000,
    "selfwake": 1000, "overflow": 1000, "remote": 10_000, "inject": 10_000,
    "mutex": 1000, "blocking": 1500, "handoff": 1500, "timer": 500,
    "refresh": 3000, "renew": 3000, "frames": 3000, "tighten": 12_000,
    "watchdog": 12_000, "earlier": 10_000, "idle": 1000, "yield": 1000,
    "single": 10_000, "double": 10_000, "phase": 10_000, "paced": 10_000,
    "dispatch": 10_000, "four": 200_000, "inline": 1500,
}
BACKLOG = dict(tiny=600, stalled=5, overflow=2, consecutive=8, alternating=12,
               saturated=10, recovery=120, burst=32)
RAYON = dict(balanced=160, deep=160, wide=80, skewtree=160, dfs=2500,
             tiny=1100, medium=160, burst=600, uniform=120, skew=32, split=120, sort=160,
             empty=5000, one=2000, four=800, sixteen=200, fifo4=800, fifo16=200,
             chain=200, nested=250, reopen=250, mixed=250, injected=200,
             cold=100, hot=600)
RAYON.update({"fifo-tree": 150, "heavy-tail": 120, "striped": 120,
              "scan-eager": 100, "scan-cap": 100, "recursive-medium": 100,
              "tick-inside": 120, "tick-outside": 120, "short-request": 8000,
              "find-middle": 2500})
# Same request body from the Rayon panel on eight independent client streams.
BRIDGE = {"hot": 256, "short-request": 2048, "find-middle": 256, "four": 100,
          "chain": 100, "tiny": 48, "uniform": 10, "skew": 10, "bimodal": 32,
          "dfs": 80, "scan-eager": 16, "medium": 12, "striped": 10, "deep": 16}
CONTROL = {"noop": 200_000, "yield-only": 200_000, "bsd-only": 200_000}
# HTTP name -> (server operation, offered requests/s, connections).
HTTP = {
    "ping": ("ping", 15_000, 16), "ping60": ("ping", 60_000, 64),
    "echo": ("echo", 4000, 16), "relay": ("relay", 10_000, 16),
    "downstream": ("downstream", 4000, 64), "fork": ("fork", 10_000, 16),
    "mixed": ("mixed", 10_000, 100), "pipeline": ("pipeline", 600, 24),
    "fanin": ("fanin", 4000, 32), "skew": ("skew", 4000, 32),
    "first": ("first", 4000, 32), "sliced": ("sliced", 4000, 32),
    "bounded-relay": ("bounded-relay", 10_000, 16),
    "bounded-fork": ("bounded-fork", 10_000, 16),
}
CHURN = {"one": 1500, "wide": 160, "forest": 160, "set": 160,
         "race": 160, "yield": 100, "shared": 2000, "current": 2000,
         "mailbox": 1000, "deadline": 500, "stream": 1000, "timed-stream": 500}
REMOTE = {"idle": 32, "busy1": 8, "busy2": 8, "local": 32, "chain": 256}
FAIR = {"long-first": 40, "short-first": 40, "shuffled": 40}
TICKS = {"inside": 1000, "outside": 1000}
SUITES = {"churn": CHURN, "remote": REMOTE, "fair": FAIR, "ticks": TICKS,
          "probe": PROBE, "backlog": BACKLOG, "rayon": RAYON, "bridge": BRIDGE,
          "control": CONTROL, "http": {k: ceil(2*r/n) for k, (_, r, n) in HTTP.items()}}


def arms(suite, case, workers):
    if suite == "fair":
        return ["tokio", "unslow", "unslow4", "rayon"]
    if suite == "control":
        return ["os"]
    if suite == "rayon":
        if case in ("cold", "injected", "tick-inside", "tick-outside"):
            return ["rayon"]
        return ["rayon", "session"]
    if suite == "bridge":
        modes = ["shared", "home", "spare"]
        if workers > 2 and workers % 2 == 0:
            modes.append("pairs")
        if workers == 1:
            modes = ["shared"]
        return [f"{engine}-{policy}" for engine in ("tokio", "unslow", "unslow4")
                for policy in modes]
    if suite == "probe" and case == "handoff":
        return ["tokio"]
    return ["tokio", "unslow", "unslow4"]


def expected(suite, case, n, rounds):
    """Operations, primary samples and secondary samples. HTTP counts can vary."""
    if suite == "bridge":
        return (8 * rounds, 7 * rounds, rounds) if case == "bimodal" else (8 * rounds, 8 * rounds, 0)
    if suite == "churn":
        waves = rounds * (1 if case == "one" else 12)
        return (waves * (63 if case == "forest" else 64), waves,
                waves if case in ("race", "yield", "set") else 0)
    if suite == "remote":
        return rounds * (1000 if case in ("chain", "busy2") else 10000), rounds, 0
    if suite == "fair":
        return rounds * 12, rounds * 6, rounds * 6
    if suite == "backlog":
        total = rounds * (10_000 if case == "overflow" else 128 * (n if case == "saturated" else 1))
        return total, total, total
    if suite == "rayon":
        return rounds, rounds, 8 * rounds if case.startswith("tick-") else 0
    if suite == "control":
        return rounds, rounds, 0
    if suite != "probe":
        raise ValueError(suite)
    if case == "idle":
        return rounds, 0, 0
    if case in ("refresh", "renew", "frames"):
        return 12 * 64 * rounds, 12 * rounds, 0
    if case in ("tighten", "watchdog"):
        return 64 * rounds, rounds, 0
    if case in ("tcp", "uds"):
        return 32 * rounds, rounds, 0
    if case == "mixed":
        return 64 * rounds, 56 * rounds, 8 * rounds
    if case == "paced":
        return 2 * rounds, rounds, rounds
    if case in ("burst", "tiny"):
        widths = (1, 8, 64, 256) if case == "burst" else (1, 2, 4, 8)
        cycles, rest = divmod(rounds, 4)
        count = cycles * sum(widths) + sum(widths[:rest])
    elif case in ("local", "remote", "cpu", "yield", "selfwake", "mutex", "timer"):
        count = 64 * rounds
    elif case in ("lanes", "handoff", "blocking", "inline"):
        count = 8 * rounds
    elif case == "four":
        count = 4 * rounds
    elif case == "overflow":
        count = 1024 * rounds
    else:
        count = rounds
    return count, count, 0
