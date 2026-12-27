"""Fixed cells and trial order. Each row names one fresh child process."""

from itertools import product
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "admission"))
import bench

FOUR = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
SIX = (0, 1, 5, 2, 4, 3)
SIZES = ((1, 4096), (32, 1024), (128, 256), (10000, 10))
SHAPES = (
    # owners, allowed CPUs, width, waves, arithmetic rounds
    (1, 1, 1, 4096, 24),
    (1, 1, 32, 1024, 24),
    (1, 1, 128, 256, 24),
    (1, 1, 10000, 10, 24),
    (1, 1, 10000, 10, 0),
    (1, 8, 128, 256, 24),
    (1, 8, 10000, 10, 24),
    (4, 4, 128, 256, 24),
    (8, 8, 128, 256, 24),
)
ORIGINS = ("external", "inside")
SCOPE = ("stock", "stock-ct", "owner", "owner-ct", "separate", "reserve")
POLICIES = ("base", "armed", "flag", "both")
ENTRY = ("old", "repeat", "sole", "single")
MULTI = ("requests", "paired-requests")
LABELS = {
    **dict.fromkeys(MULTI, ("workers", "allowed", "width", "waves", "rounds", "placement")),
    "post": ("placement",),
    "balanced": ("placement",),
    "modes": ("width", "placement", "allowed"),
    "wait": ("allowed", "waiting"),
    "turn": ("allowed", "width", "arm", "placement"),
    "repeat": ("arm", "placement", "width"),
    "long": ("arm", "placement", "width"),
    "pool": ("profile", "allowed", "engine"),
}


def requests(paired):
    engines = ENTRY if paired else (*ENTRY[:3], "stock")
    points = list(product(SHAPES, ORIGINS))
    for b in range(12):
        cells = list(enumerate(points))
        random.Random(261682 + b + 999 * paired).shuffle(cells)
        for k, ((workers, cpu, width, waves, rounds), place) in cells:
            shift = random.Random(261700 + k + 100 * (b // 4)).randrange(4)
            for pos, i in enumerate(FOUR[(shift + b) % 4]):
                yield dict(
                    block=b,
                    position=pos,
                    workers=workers,
                    allowed=cpu,
                    width=width,
                    waves=waves,
                    rounds=rounds,
                    engine=engines[i],
                    placement=place,
                )


def posting(balanced):
    for b in range(16):
        for j in range(3):
            origin = (b + j) % 3
            place = (*ORIGINS, "entered")[origin]
            # The first series rotates, but a particular placement can
            # appear more often in one position. Preserve and retest it.
            order = b + origin if balanced else b + 3 * j + b // 4
            for pos, i in enumerate(FOUR[order % 4]):
                yield dict(block=b, placement=place, position=pos, arm=ENTRY[i])


def client(block, pos, mode, size, origin="inside", allowed=1):
    width, waves = size
    return dict(
        block=block,
        position=pos,
        arm=mode,
        workers=1,
        allowed=allowed,
        width=width,
        waves=waves,
        placement=origin,
        rounds=24,
        engine="stock" if mode.startswith("stock") else "owner",
    )


def modes():
    orders = [tuple(SCOPE[(shift + i) % 6] for i in SIX) for shift in range(6)]
    orders += [row[::-1] for row in orders]
    for b in range(12):
        cells = list(enumerate(product(SIZES, ORIGINS, (1, 8))))
        random.Random(262231 + b).shuffle(cells)
        for k, (size, place, mask) in cells:
            for pos, mode in enumerate(orders[(b + k) % 12]):
                yield client(b, pos, mode, size, place, mask)


def notifications(wait):
    if wait:
        points = list(product((0, 4), (1, 8)))
    else:
        points = list(product(("separate",), SIZES, ORIGINS, (1, 8)))
        points += list(product(("owner-ct", "owner"), SIZES[1:3], ORIGINS, (1,)))
    for b in range(12):
        cells = list(enumerate(points))
        random.Random(262310 + b).shuffle(cells)
        for k, spec in cells:
            shift = random.Random(262330 + k + 100 * (b // 4)).randrange(4)
            for pos, j in enumerate(FOUR[(shift + b) % 4]):
                if wait:
                    yield dict(
                        variant=POLICIES[j], block=b, position=pos, waiting=spec[0], allowed=spec[1]
                    )
                else:
                    yield dict(variant=POLICIES[j], **client(b, pos, *spec))


def repeats():
    rng = random.Random(262511)
    points = list(product(("separate", "owner-ct", "owner"), SIZES[1:3], ORIGINS))
    for b in range(24):
        for k in rng.sample(range(len(points)), len(points)):
            for pos in range(2):
                variant = ("base", "both")[(pos + b + k) % 2]
                yield dict(variant=variant, **client(b, pos, *points[k]))


def controls(long):
    rng = random.Random(262514 if long else 262512)
    points = (32, 128) if long else list(product((1, 4, 8), bench.PROFILES))
    engines = ("owner-ct", "stock-ct", "separate") if long else bench.ENGINES
    choices = list(product(("base", "both"), engines))
    rng.shuffle(choices)
    for b in range(12 if long else 6):
        for k in rng.sample(range(len(points)), len(points)):
            shift = points[k] // 32 if long else k
            for pos, offset in enumerate(SIX):
                variant, mode = choices[(b + shift + offset) % 6]
                if long:
                    width = points[k]
                    yield dict(variant=variant, **client(b, pos, mode, (width, 1048576 // width)))
                else:
                    n, profile = points[k]
                    yield dict(
                        block=b,
                        position=pos,
                        variant=variant,
                        profile=profile,
                        allowed=n,
                        engine=mode,
                    )


def plan(name):
    generator = {
        "requests": requests(False),
        "paired-requests": requests(True),
        "post": posting(False),
        "balanced": posting(True),
        "modes": modes(),
        "turn": notifications(False),
        "wait": notifications(True),
        "repeat": repeats(),
        "long": controls(True),
        "pool": controls(False),
    }[name]
    for row in generator:
        yield {k: str(v) for k, v in row.items()}


def command(name, row, folder):
    mask = "0-" + str(int(row.get("allowed", "1")) - 1)
    variant = row.get("variant")
    if name in ("post", "balanced"):
        arm = row["arm"] if row["arm"] != "repeat" else "old"
        return ["taskset", "-c", "0", folder / (arm + "-post"), row["placement"]]
    if name == "wait":
        return ["taskset", "-c", mask, folder / ("wait-" + variant), row["waiting"]]
    if name == "pool":
        case, jobs, clients, width, rounds = bench.PROFILES[row["profile"]]
        return [
            "taskset",
            "-c",
            mask,
            folder / ("pool-" + variant),
            row["engine"],
            case,
            row["allowed"],
            str(jobs),
            str(clients),
            str(width),
            str(rounds),
        ]
    if name in MULTI:
        engine = row["engine"]
        binary = ("old" if engine in ("repeat", "stock") else engine) + "-requests"
        mode = "stock" if engine == "stock" else "owner"
    else:
        binary, mode = variant or "modes", row["arm"]
    return [
        "taskset",
        "-c",
        mask,
        folder / binary,
        mode,
        *(row[k] for k in ("placement", "workers", "width", "waves", "rounds")),
    ]
