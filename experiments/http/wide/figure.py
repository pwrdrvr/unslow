"""Display the Intel HTTP width sweep without pooling time samples between runs."""

import argparse
import gzip
from collections import defaultdict
from pathlib import Path
from statistics import median
from xml.sax.saxutils import escape

import report
import run
from wide import width

BLUE = "#2c55ba"
TEAL = "#007364"
INK = "#162c42"
MUTED = "#476178"
CHARTS = [
    ("rate", "Throughput", "thousand replies/s", (100, 140, 180, 220, 260)),
    ("total_cpu_ns", "Combined CPU", "µs per reply", (60, 70, 80, 90, 100)),
    ("p99_us", "p99", "ms", (0, 1, 2, 3, 4)),
    ("p999_us", "p99.9", "ms", (8, 13, 18, 23, 28)),
]


def ranges(rows):
    samples = defaultdict(list)
    for row in rows:
        s = row["spec"]
        if s["panel"] != "oha32":
            continue
        run.require(s["case"] == "echo" and s["jobs"] == 65536 and s["lanes"] == 128, "echo setup")
        values = report.costs(row)
        for metric, *_ in CHARTS:
            samples[s["arm"], metric, s["seed"]].append(values[metric])
    for n in width.WIDTHS["oha32"]:
        for engine in ("T", "U"):
            for metric, _, _, _ in CHARTS:
                pair = [samples[engine + str(n), metric, seed] for seed in width.SEEDS]
                run.require(all(len(v) == 8 for v in pair), "incomplete series")
                yield dict(
                    workers=n,
                    engine=engine,
                    metric=metric,
                    low=min(map(min, pair)),
                    first=median(pair[0]),
                    second=median(pair[1]),
                    high=max(map(max, pair)),
                )


def svg(data):
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="700" viewBox="0 0 1080 700" role="img" aria-labelledby="title desc">',
        '<title id="title">HTTP echo with 4 to 32 workers on one 32-vCPU Intel host</title>',
        '<desc id="desc">Both pools peak at eight workers. At 32 workers Unslow has higher throughput and lower CPU and p99, while p99.9 ranges overlap. Each thin vertical line spans all 16 observations. The two points show medians of eight runs each.</desc>',
        '<rect width="1080" height="700" fill="#ffffff"/>',
        '<g font-family="Arial, Helvetica, sans-serif">',
    ]

    def text(x, y, body, size=16, color=INK, weight=400, align="start"):
        parts.append(
            f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" font-weight="{weight}" text-anchor="{align}">{escape(str(body))}</text>'
        )

    def line(x1, y1, x2, y2, color, stroke=1):
        parts.append(
            f'<line x1="{x1}" y1="{y1:.2f}" x2="{x2}" y2="{y2:.2f}" stroke="{color}" stroke-width="{stroke}"/>'
        )

    def dot(x, y, c, fill):
        parts.append(
            f'<circle cx="{x}" cy="{y:.2f}" r="5" fill="{c if fill else "#ffffff"}" stroke="{c}" stroke-width="2.5"/>'
        )

    text(30, 42, "Both pools peaked at eight workers", 29, weight=700)
    text(
        30,
        74,
        "64 KiB HTTP/1.1 echo   ·   128 persistent connections   ·   32 Intel vCPUs",
        18,
        MUTED,
    )
    for x, label, color in [(814, "Tokio", BLUE), (927, "Unslow", TEAL)]:
        line(x, 39, x + 21, 39, color, 5)
        text(x + 30, 45, label, 18, color, 700)
    for i, (metric, title, unit, ticks) in enumerate(CHARTS):
        left, top = 30 + i % 2 * 525, 102 + i // 2 * 258
        text(left, top + 24, title, 21, weight=700)
        text(left + 472, top + 24, unit, 16, MUTED, align="end")
        x = left + 52

        def y(v):
            run.require(ticks[0] <= v <= ticks[-1], "value beyond fixed chart bounds")
            return top + 198 - 148 * (v - ticks[0]) / (ticks[-1] - ticks[0])

        for tick in ticks:
            line(x, y(tick), x + 420, y(tick), "#d6e1e9")
            text(x - 12, y(tick) + 5, tick, 15, MUTED, align="end")
        for j, n in enumerate(width.WIDTHS["oha32"]):
            center = x + 53 + j * 105
            text(center, top + 226, n, 17, weight=700, align="middle")
            for engine, dx, c in (("T", -17, BLUE), ("U", 17, TEAL)):
                (point,) = [
                    row
                    for row in data
                    if row["metric"] == metric and row["workers"] == n and row["engine"] == engine
                ]
                # Only the figure uses thousands of replies/s, µs of CPU and ms of latency.
                a = {key: point[key] / 1000 for key in ("low", "high", "first", "second")}
                label = "Tokio" if engine == "T" else "Unslow"
                hint = f"{label}, {n} workers. Medians {a['first']:.2f} and {a['second']:.2f} {unit}. Range {a['low']:.2f} to {a['high']:.2f}."
                parts.append(f"<g><title>{escape(hint)}</title>")
                mid = center + dx
                line(mid, y(a["low"]), mid, y(a["high"]), c, 2)
                for v in (a["low"], a["high"]):
                    line(mid - 5, y(v), mid + 5, y(v), c, 2)
                dot(mid - 6, y(a["first"]), c, True)
                dot(mid + 6, y(a["second"]), c, False)
                parts.append("</g>")
    text(540, 620, "Workers per server", 17, weight=700, align="middle")
    line(30, 640, 1050, 640, "#c2d1db")
    dot(38, 668, INK, True)
    text(53, 674, "First series", 16)
    dot(180, 668, INK, False)
    text(195, 674, "Second series", 16)
    text(
        365,
        674,
        "Points show eight-run medians. Lines span all 16 runs per runtime and width.",
        16,
        MUTED,
    )
    return "\n".join(parts + ["</g>", "</svg>", ""])


def generate(folder, check):
    with gzip.open(folder / "width.jsonl.gz", "rt") as f:
        data = list(ranges(width.read(f, width.cases())))
    for name, content in (("echo-width.svg", svg(data)), ("echo-width.csv", report.table(data))):
        path = folder / name
        if check:
            run.require(path.read_bytes() == content.encode(), "changed " + name)
        else:
            with path.open("xb") as file:
                file.write(content.encode())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    generate(Path(__file__).resolve().parent / "results/intel-followup", a.check)
