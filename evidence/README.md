# What locality buys

The [cooldown experiment](../experiments/rescue/README.md) measures delay
to the first child poll behind a blocked parent, including the cases in
which a recent transfer postpones rescue. The [processor comparison](../experiments/platform/README.md)
reports Intel, AMD and Arm results separately.

See the [newer runtime measurements](compatibility/README.md) and
[Tokio compatibility report](../compat/tokio/README.md) for the expanded
API and caller-driven reactor. The three-host data below remain tied to
their original revision.

The multi-owner chain and fanout results are the strongest reason to use this
scheduler. On all three Linux hosts, with four or eight CPUs allowed, both
Unslow configurations used less CPU per job, processed more jobs per second
and improved both measured tails in these two workloads. A single busy queue
and socket echo exposed serious regressions. No configuration won everywhere.

These are measurements of [`3a56fa5`](https://github.com/pwrdrvr/unslow/tree/3a56fa565421b0c417a5ead5ee0b8b5f592a6f90),
before the TLS and shutdown fixes and subsequent scheduling work. Use a
current build for applications. The historical checkout is useful for
reproduction. See the [runtime design](../docs/runtime.md) for current policy.

- [Sharing the first suspension lock](../experiments/registration/README.md) records a rejected attempt to save an extra lock and reference on sleeping tasks.
- [Later runtime comparison](../experiments/bursts/RELEASE.md) checks
  `5ac68ac` against the historical version and Tokio with matched jobs
  and separate Linux CPU affinity controls.
- [CPU-affinity results](pinned.md) give all the per-host medians at 1, 4 and 8 CPUs.
- [Unrestricted results](unrestricted.md) keep the same worker budgets and
  allow the OS to schedule extra threads on any guest CPU.
- [Apple M2 Max](m2.md) covers the same six scheduler orders on macOS
  with no affinity restriction.
- [Raw results](measurements/) include the six repetitions, control programs,
  disassembly counts, CPU topology, build hashes and release test summaries.
- The [sibling burst study](../experiments/bursts/README.md) compares newer
  revisions and isolates a first-batch delay with a controlled cooldown sweep.
- [Adjacent group sizes](../experiments/bursts/BOUNDARIES.md) and
  [incremental sharing](../experiments/bursts/INCREMENTAL.md) check costly,
  tiny, alternating and paused children at the handoff boundaries.
- [Fresh request after a handoff](../experiments/bursts/FRESH.md) includes
  300 repeated triples and 18 paired controls at each affinity setting.
- [Single-owner I/O](../experiments/echo/README.md) covers fixed-work TCP
  exchanges and independent timer deadlines with optional driver batching.
- [Initial x86 audit](analysis/linux-x86.md) and [flip-queue experiment](../experiments/flip/README.md)
  cover earlier revisions. [Kernel accounting](kernel/README.md) explains why
  counting context switches alone can give the wrong answer.

## Nested chains

Each job spawns a child that spawns a leaf and joins it. The parent joins the
child. Thirty-two clients perform 262,144 jobs with 16 arithmetic rounds per
leaf. This is deliberately sensitive to scheduler overhead. The table uses
CPU affinity. Each cell lists **Tokio / U1 / U4**.

| Host | CPUs | Process CPU ns/job | Million jobs/s | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Intel | 1 | 505 / 533 / 548 | 1.98 / 1.88 / 1.82 | 23.1 / 28.3 / 30.2 |
| Intel | 4 | 2,560 / 580 / 580 | 1.56 / 6.20 / 6.74 | 30.9 / 12.0 / 11.8 |
| Intel | 8 | 3,780 / 597 / 571 | 2.10 / 12.23 / 13.25 | 29.4 / 4.8 / 4.7 |
| AMD | 1 | 366 / 323 / 335 | 2.73 / 3.10 / 2.99 | 32.7 / 28.4 / 30.6 |
| AMD | 4 | 1,097 / 344 / 334 | 3.64 / 11.19 / 11.66 | 15.8 / 10.8 / 10.6 |
| AMD | 8 | 1,923 / 331 / 343 | 4.12 / 22.94 / 15.90 | 12.9 / 3.8 / 3.6 |
| Graviton | 1 | 828 / 835 / 851 | 1.21 / 1.20 / 1.18 | 31.2 / 39.4 / 40.9 |
| Graviton | 4 | 2,371 / 905 / 911 | 1.68 / 4.13 / 4.27 | 29.2 / 15.3 / 13.7 |
| Graviton | 8 | 3,331 / 901 / 992 | 2.38 / 8.48 / 7.83 | 23.8 / 6.6 / 6.8 |

On eight CPUs U1 used 73–84% less process CPU and ran 3.56–5.82 times as
many chains per second. The one-CPU result depended on the machine. U1
used about 12% less CPU on AMD, stayed within 1% on Graviton, and used
5.5% more on Intel. U1's median move count was zero in all nine rows.
Tokio also kept most spawn edges local. The counts alone cannot establish
how much of the difference came from movement, shared state or code generation.

## Apple M2 Max

This [separate series](measurements/m2/all.csv) used the same commit, profiles
and checksums, with Rust 1.94.1 on [eight performance and four efficiency
cores](measurements/m2/machine.txt). The machine was reserved for the run.
macOS chose thread placement across all cores. A budget of one here can
therefore use additional CPU for the injector, coordinator or I/O driver.
The following chain medians use the same Tokio / U1 / U4 order.

| Budget | Process CPU ns/job | Million jobs/s | p99 µs |
| ---: | ---: | ---: | ---: |
| 1 | 356 / 262 / 269 | 2.81 / 3.82 / 3.74 | 19.88 / 15.56 / 16.56 |
| 4 | 2,108 / 310 / 336 | 1.88 / 12.33 / 10.78 | 38.79 / 5.17 / 5.67 |
| 8 | 3,863 / 433 / 462 | 2.00 / 15.16 / 14.26 | 38.31 / 4.92 / 4.79 |

Across [all 21 settings](m2.md), U1 met the screen below 14 times, U4
13 times. Both had six losses. At budget one, U1 fanout throughput rose
29% while p99 worsened 48%. At budget eight, U1 echo charged 36% more CPU
and p99 grew 22%. U1 skew throughput rose 7% while p99.9 grew from 247 to
618 µs. The [rescue probe](measurements/m2/rescue.csv) reported 100/100
successful receives whenever Unslow had another worker, with
p99 delays between 1.14 and 1.17 ms. Each one-physical-worker control ran
five times at this revision. Tokio had no successful receives at any budget.

## Tradeoffs

All numbers in this section use CPU affinity. The seven workload shapes,
three budgets and three guests give 63 settings for each configuration.
As a descriptive screen we require 5% less CPU and 5% more throughput for
a win. We flag a loss first if CPU rises over 5%, throughput falls over 5%,
p99 rises over 5% or p99.9 rises over 10%. U1 had **29 wins and 28 losses**.
U4 had **32 wins and 28 losses**. The remaining settings had small changes
or partial wins. These thresholds were chosen for reporting. Six process
runs and one machine per CPU model do not establish statistical significance.

- **Compute.** Increasing the leaf work from 16 to 1,024 rounds made CPU
  and throughput nearly equal at one CPU. At four CPUs on AMD, U1 saved
  21% CPU but achieved only 73% of Tokio's throughput.
- **Fanout.** At one CPU, a window of 16 improved throughput by 5–16% for
  U1, while p99 nearly doubled. Tokio's p99.9 was much worse. The choice of
  percentile changes the conclusion.
- **Yield.** U1 improved throughput by 15–22% at one CPU, but p99 rose by
  5–12%. At eight CPUs both configurations passed the screen on all hosts.
- **Skew.** One producer issuing 512 medium-cost jobs per wave used less
  CPU at eight CPUs. U1's p99.9 grew to 1.50, 4.54 and 2.84 times Tokio's
  on Intel, AMD and Graviton. Coarse splitting still left long tails.
- **External injection.** U1 improved at one and four CPUs. At eight on
  Intel, it spent 24% more CPU. Unrestricted placement also changed the
  apparent advantage of a one-CPU injector. The injector competes with the
  worker when both are pinned to one CPU.
- **TCP loopback.** At one CPU U1 spent 64–67% more CPU, and p99 was
  3.37–3.58 times Tokio's. At eight CPUs p99.9 still regressed on every
  host. The driver is a separate thread. Waking a worker and reentering
  the reactor can cost more than doing the work on an integrated runtime.

### Worker provisioning

Tokio and U1 use one pool worker per budget unit. U4 creates four, normally
letting one drive its owner queue while three wait. The caller, coordinator,
driver and any overlapping replacement polls all contribute to CPU time.
The affinity runs constrain the whole process to one logical CPU per selected
physical core. They do not pin a specific thread to a core. A matching
`cpu_budget` alone does not enforce this limit.

Across 21 workload/host pairs at one CPU, the median U4/U1 ratio was 1.021
for process CPU, 0.979 for throughput and 1.060 for p99. At eight CPUs these
ratios were 1.000, 1.005 and 1.000. The eight-CPU throughput ratios ranged
from 0.69 to 1.51. Extra workers mainly provide a way to recover from a
stuck poll. They do not guarantee a higher steady-state rate. Compare
individual settings with `python3 -B scripts/results.py --reference unslow1`.

### Blocked parent

The [rescue probe](../examples/rescue.rs) spawns one child, then blocks
synchronously inside its parent poll waiting for that child. Each guest
ran 100 measured attempts per setting after two warmups, except for the
two one-worker negative controls, which ran five. These use unrestricted
placement and fixed engine order. Each pool persists across attempts, so
cooldown can carry over.

| Configuration | Parent received before timeout per guest | Range of per-guest p99 to first child poll |
| --- | ---: | ---: |
| One worker, Tokio or U1 | 0/5 | Five samples only |
| Tokio, 2 / 4 / 8 workers | 0/100 in each | About 20 ms |
| U1, 2 / 4 / 8 owners | 100/100 in each | 1.15–1.23 ms |
| U4, 1 / 2 / 4 / 8 owners | 100/100 in each | 0.90–1.25 ms |

The child timestamps first entry relative to the beginning of spawn. The
parent's 20 ms timeout starts after spawn returns. A successful receive does
not establish that the parent slept. This probe specifically traps a lone
child behind a synchronous wait. A blocked poll cannot be interrupted.
There is no guarantee if all workers are blocked. See [Intel](measurements/intel/rescue.csv),
[AMD](measurements/amd/rescue.csv) and [Graviton](measurements/graviton/rescue.csv).

## Protocol

Ubuntu 24.04.5 LTS, Linux 7.0.0-1021-aws, rustc 1.100.1, LLVM 23.1.5 and
locked Tokio 1.55.0. The three guests were a Xeon Platinum 8488C with
16 cores and 32 threads, an EPYC 9R14 with 16 cores and 16 threads, and
Neoverse V1 with 16 cores and 16 threads. Each passed the full 42-test
release suite including doctests on this revision.

`examples/compare.rs` includes [one async body](../examples/shared/work.rs)
twice in the same release executable. Only its scheduler import differs.
Each process warms a pool on one eighth of the work, then times one fixed
run. Work includes creating clients and tasks, collecting results and,
for echo, socket setup and teardown. Pool creation, warmup, destruction
of the returned result vectors, per-index oracle checks, sorting and pool
shutdown are outside the interval. Metrics are snapshots. A final park or
cleanup can land on either side of the boundary.

- CPU ns/job is `1,000 × (user µs + system µs) / jobs`, using process
  `getrusage` around the wall clock interval. Throughput uses jobs divided
  by elapsed time. Cores are CPU time divided by wall time.
- Each job contributes a latency sample. Fanout, skew and injection measure
  spawn through **ordered collection**, including time behind earlier joins.
  Chain includes both joins. Echo measures a request and reply. Yield measures
  one suspension, resumption and the arithmetic. p99.9 uses nearest rank.
- Each cell is a median of six fresh processes with all six permutations
  of the three schedulers. Percentiles are taken within each process before
  taking the median. There is no outlier trimming. Ratios divide medians.
- `moves` counts Unslow dequeues on a different physical worker from the
  one recorded at placement. The raw cause columns sum to this count.
  `cross_edges` and `resume_changes` compare application thread IDs.
  Chain has two opportunities for each per job. Injection always crosses
  from caller to worker. Echo does not sample spawn edges. A blank counter
  means unavailable.
- Linux `/proc/stat` deltas span the entire subprocess and all guest CPUs.
  Recorded steal ticks over both placements were 12/294,270 for Intel,
  2/132,367 for AMD and 0/153,027 for Graviton. This is a coarse check on
  host contention. Other sources of noise remain.

## Reproduction

Run the original experiment in a fresh checkout of `3a56fa5` on an idle
Linux host with at least eight usable physical cores. The selected CPU sets
on these three guests were `0`, `0-3` and `0-7`. Check `lscpu -p=CPU,CORE,SOCKET`
before choosing your own. The published `pinned.csv` concatenates the
three affinity files in budget order, retaining the header once.

```sh
cargo build --locked --release --features tokio --example compare --example rescue --example calibrate
cargo test --locked --release --all-features -- --test-threads=1
target/release/examples/calibrate > target/calibrate.csv
target/release/examples/rescue 100 > target/rescue.csv
python3 -B scripts/bench.py --repeat 6 --out target/all.csv
for n in 1 4 8
do
    taskset -c "0-$((n - 1))" python3 -B scripts/bench.py --cpus "$n" --repeat 6 --out "target/pinned-$n.csv"
done
```

On the current checkout, replay the saved results without running any Rust
work. The CSV report includes min and max across repetitions, user and system
cost per job, context switches, transfer causes and observed thread changes.

```sh
python3 -B -m unittest discover -s scripts
python3 -B scripts/results.py
python3 -B scripts/results.py --placement all
python3 -B scripts/results.py --host m2
python3 -B scripts/results.py --csv > summary.csv
python3 -B scripts/bench.py --summary evidence/measurements/amd/pinned.csv
```
