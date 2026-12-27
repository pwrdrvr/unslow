# Why the one-worker fanout percentiles move in opposite directions

At width 16, the original benchmark on one pinned Linux CPU reported a
**139 µs p99 and 14.76 ms p99.9 on Tokio**. Unslow with one physical
worker gave **256 µs and 289 µs**. All six pairs showed the same tradeoff.
A queue that makes most waves faster can still leave a few children waiting
through thousands of other jobs. A caller that consumes the joins in order
also waits to observe already completed siblings.

## The unmodified comparison

These are medians of six fresh process measurements per cell. Width is
the maximum number of children per client before joining them. CPU is
user plus system time per verified result. The latency here runs from
immediately before spawning a child to consuming its join in submission
order. It includes the rest of the wave's submissions.

| Width | Executor | CPU ns/job | Million jobs/s | p99 µs | p99.9 µs |
| ---: | --- | ---: | ---: | ---: | ---: |
| 8 | Tokio | 324 | 3.09 | 137 | 167 |
| 8 | Unslow 1 | 323 | 3.10 | 134 | 167 |
| 9 | Tokio | 338 | 2.96 | 166 | 229 |
| 9 | Unslow 1 | 338 | 2.96 | 165 | 196 |
| 10 | Tokio | 339 | 2.95 | 122 | 6,351 |
| 10 | Unslow 1 | 328 | 3.05 | 162 | 189 |
| 16 | Tokio | 370 | 2.71 | 139 | 14,757 |
| 16 | Unslow 1 | 350 | 2.86 | 256 | 289 |
| 16 | Unslow 4 | 358 | 2.80 | 260 | 298 |

With one owner, Unslow 4 has three additional parked reserves. At width 16
the paired CPU change for Unslow 1 relative to Tokio ranged from −24.7% to
+0.2% on the pinned CPU. The CPU result is less consistent than the latency
tradeoff. With all eight guest CPUs available to the processes and still a
one-owner budget, median p99.9 at width 16 was 16.83 ms on Tokio, 365 µs on
Unslow 1 and 376 µs on Unslow 4. At widths 8 and 9 the three p99.9 medians
were all below 400 µs in both affinity configurations.

[All medians](results/report.csv) · [paired changes and ranges](results/effects.csv)
· [288 process records](results/data.csv)
· [37,872 individual tail records](results/data.tails.csv.gz)

## Separating execution from observation

A second executable adds monotonic timestamps at the start of the child
body, at the end of its computation and just after awaiting its join.
The launch timestamp already exists. A diagnostic build also samples the
stock worker's queue overflow counter around the measured interval.
This version adds work and changes memory layout. For example, stock
Tokio at width 16 went from 370 to 510 ns of CPU per job on the pinned
CPU. Use the first experiment for timing.

| Width | Median Tokio overflows | Launch to completion p99.9 µs | Other child starts before this child, p99.9 | At least half before completion | Over half behind earlier siblings |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | 0 | 188 | 251 | 223 | 40 |
| 9 | 0 | 209 | 287 | 231 | 32 |
| 10 | 12 | 9,079 | 18,080 | 197 | 66 |
| 16 | 14 | 19,523 | 38,777 | 170 | 93 |

The final two columns describe the **263 longest launch-to-observation
times in each process**, with the median count shown here. For each child
we compare its own completion with the latest completion of any earlier
sibling in the same wave. The excess, if positive, is time during which
that child's result could not be observed in order. This is a lower bound
on observation delay. The residual includes dispatch of the parent.
We report it as `other` when neither interval accounts for half. The
classification uses individual records. Subtracting two population
percentiles would lose the correspondence.

An [independent lower bound](results/overlap.csv) uses just the retained
timestamps. Among 5,647 observations classified as waiting primarily
for an earlier sibling, 5,573 have an earlier sibling in the saved tail
whose finish timestamp alone establishes that much delay. That includes
all 391 pinned Tokio observations at width 10 and all 547 at width 16.
The remaining 74 require information from outside the retained tail.

With 32 clients and a single most-recent child kept aside, a simple
occupancy estimate is 32 × (width − 1). It reaches 256 at width 9 and
288 at width 10. This predicts the boundary in the stock queue counter.
In all 24 diagnostics at widths 8 and 9 across both affinities, the
stock counter stayed zero. It rose by 11–14 in every one of the 24
diagnostics at widths 10 and 16. The observations support an association
between queue overflow and the long delays. They cannot identify which
individual jobs were moved. The diagnostic counts starts of other children,
excluding polls of parents and any other runtime work. The Unslow column
for this stock-specific overflow counter is a placeholder zero.

## Reproduction

The guest used Ubuntu 24.04.4, an AMD EPYC CPU, eight vCPUs, Rust 1.97.1,
Tokio 1.55.0 and the executor and examples at
[d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878).
Use the scripts from this directory with the original sources. The
staged copy leaves the actual benchmark untouched.
The control was built with the ordinary Tokio feature. The diagnostic
build uses the developer dependency with `tokio_unstable` for the stock
worker counter. Both use the same no-driver fanout setup.

Each measured run verifies 262,144 results over 32 clients at 24 rounds
against a per-index oracle and checksum `11329707432125393952`. Warmup is
32,768 jobs on the same pool. The runner alternates diagnostic-first and
control-first, shuffles width and affinity groups, and uses all six engine
orders. It retains all results, including five open-mask process windows
with positive guest steal ticks. No pinned process recorded a steal tick.
These ticks bracket whole processes and do not isolate the measured region.

From the repository root on Linux, choose a new output directory. Pinning
uses CPU 0 by default. Change it with `--cpu` as needed.

```sh
d=experiments/fanout
out=target/orders
mkdir -p target/order-input
git archive d5813d4 Cargo.toml Cargo.lock src examples | tar xf - -C target/order-input
python3 -B "$d/stage.py" "$out" --source target/order-input
(
  cd "$out"
  cargo build --locked --features tokio --release --example compare
  RUSTFLAGS="--cfg tokio_unstable" cargo build --release --locked --example order
)
bin="$out/target/release/examples"
python3 -B "$d/run.py" "$out/data.csv" --collect "$bin/compare" "$bin/order" > "$out/report.csv"
```

For a standalone run of the diagnostic set `FANOUT_TRACE` to a new
file and optionally set `FANOUT_ALL=1` to save every child. The balanced
runner keeps just the tail. To verify the archived results offline, run

```sh
cd experiments/fanout
python3 -B -m unittest
python3 -B run.py results/data.csv | diff -u results/report.csv -
python3 -B run.py results/data.csv --effects | diff -u results/effects.csv -
python3 -B run.py results/data.csv --overlap | diff -u results/overlap.csv -
```
