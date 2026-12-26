# When more CPU buys more work

The original three machines and the [later eight-vCPU guest](#does-doubling-from-four-to-eight-pay)
ran the same work. The guest used a newer scheduler and a different
toolchain. Compare widths within each run. The two series cannot measure
the effect of upgrading the runtime.

Thirty-two independent client chains are enough to keep all eight CPUs
busy on Linux. What matters is how much work those CPUs finish. In the
AMD runs, Tokio used the equivalent of 7.93 CPUs and completed 1.51× as
many jobs per second as its own one-CPU baseline. Unslow with eight
ordinary workers used 7.55 CPUs and completed 7.30× as many.

This is an accounting check on the [six-run affinity
study](../../../evidence/README.md) at `3a56fa5`. No additional timing runs
enter these numbers. The original report uses process medians. Here we
**sum the six equal job counts and times** at each setting so CPU, elapsed
time and unused capacity add up exactly. This weights a slow process by
all the time it took. For example, AMD U1 at eight CPUs achieved 22.59
million jobs/s over all six intervals and 22.94 million at the median.
Each percentile remains the median of six process percentiles.

## Nested spawn and join

The two numbers in each cell are **throughput multiplier / CPU cost
multiplier** relative to the same implementation at one CPU. At eight
CPUs the ideal pair is 8 / 1. Each process runs 262,144 jobs. The same
32 clients each spawn and join a child that spawns and joins a leaf.
The leaf does 16 arithmetic rounds. U1 has one worker per budget unit.
U4 has four, with the same CPU affinity as the other processes.

| Machine | CPUs | Tokio | U1 | U4 |
| --- | ---: | ---: | ---: | ---: |
| Intel Xeon 8488C | 4 | 0.80 / 5.00 | 3.05 / 1.10 | 3.69 / 1.05 |
| Intel Xeon 8488C | 8 | 1.04 / 7.56 | 6.08 / 1.14 | 7.31 / 1.04 |
| AMD EPYC 9R14 | 4 | 1.33 / 3.00 | 3.63 / 1.06 | 3.90 / 0.99 |
| AMD EPYC 9R14 | 8 | 1.51 / 5.25 | 7.30 / 1.03 | 5.75 / 1.02 |
| Graviton3 | 4 | 1.38 / 2.89 | 2.35 / 1.09 | 3.59 / 1.08 |
| Graviton3 | 8 | 1.92 / 4.12 | 7.16 / 1.07 | 6.80 / 1.14 |

All 36 comparisons of Tokio at four or eight CPUs to its one-CPU run
with the same trial number had higher CPU per job. **User time accounted
for at least 96.8% of that increase in every pair.** The range was
96.89–100.74%. A decrease in system time can give a share over 100%.
These measurements leave little of the extra cost in directly billed
kernel time. They cannot distinguish work stealing from unrelated shared
state, task lifetimes, cache effects, or indirect costs of switching.
The [kernel probes](../../../evidence/kernel/README.md) ask a different
question about calls, polls and actual switches. Width order was fixed.
The range is a description of these runs, with no independence assumption.

## Where the elapsed time went

Given N available CPUs, let W be wall time per job and C be total process
CPU per job. The unused capacity per job is NW − C. Subtract the one-CPU
baseline of each term and divide by N to express each change in **elapsed
nanoseconds per job**. The identity holds for every setting.

    Wₙ − W₁/N = (userₙ − user₁)/N + (sysₙ − sys₁)/N
                + ((N Wₙ − Cₙ) − (W₁ − C₁))/N

| AMD at eight CPUs | Elapsed gap to 8× | User CPU | System CPU | Unused capacity |
| --- | ---: | ---: | ---: | ---: |
| Tokio chain | 197.01 | 194.02 | 0.72 | 2.26 |
| U1 chain | 3.86 | 1.40 | −0.01 | 2.47 |
| U4 chain | 16.48 | 0.57 | 0.38 | 15.52 |
| Tokio heavier leaf | 99.60 | 96.62 | −1.58 | 4.56 |
| U1 heavier leaf | 110.47 | 3.19 | 0.18 | 107.10 |
| U4 heavier leaf | 9.75 | −6.04 | 0.44 | 15.34 |
| U1 one wide producer | 203.47 | 6.17 | 1.57 | 195.73 |

Rounding can move the sum by 0.01 ns. Unused capacity includes time
waiting on dependencies or I/O, scheduling gaps, OS interference and
clock boundary differences. The counter does not measure a particular
worker's utilization. Affinity restricts the process to one logical CPU on
each of N cores. It does not reserve those cores exclusively or bind
individual threads.

Increasing each leaf to 1,024 rounds changes the result. U1 spends 31%
less CPU per job than Tokio at eight CPUs on AMD but uses only 5.35 CPUs
on average, leaving throughput slightly lower. U4 uses 7.47 and finishes
more. A single producer issuing 512 medium jobs at a time still leaves
both Unslow configurations at about 4.13 CPUs. Adding reserves alone
does little to resolve this imbalance.

A slow one-CPU reference can also flatter a scaling result. In AMD TCP
echo U4 scales to 8.53× at eight CPUs, yet reaches just 5.11× the
one-CPU Tokio throughput. Eight-CPU Tokio reaches 6.22× with a p99 of
119 µs against U4's 252 µs. Check both baselines and the tails.

## Does doubling from four to eight pay?

The first three rows are the original nested chains above. The last
uses [378 more pinned windows](../../../experiments/bursts/comparison-pinned.csv)
from a [separate guest run](../../../experiments/bursts/RELEASE.md)
at `5ac68ac`. Each cell reads **rate at eight divided by rate at
four / CPU cost per job at eight divided by cost at four**.
Perfect scaling in this step gives 2 / 1.

| Machine | Tokio | U1 | U4 |
| --- | ---: | ---: | ---: |
| Intel Xeon 8488C | 1.31 / 1.51 | 1.99 / 1.04 | 1.98 / 0.99 |
| AMD EPYC 9R14 | 1.13 / 1.75 | 2.01 / 0.97 | 1.47 / 1.03 |
| Graviton3 | 1.39 / 1.43 | 3.05 / 0.99 | 1.90 / 1.05 |
| AMD guest, newer build | 0.95 / 1.87 | 1.11 / 1.35 | 1.38 / 1.11 |

The 3.05× step on Graviton starts from weak four-CPU utilization. U1
used 2.55 CPUs there and 7.69 at eight. Its speedup from one to eight
remains 7.16×. A fast local step can hide a poor starting point.

On the newer guest, U1 completed 2.29, 7.95 and 8.81 million jobs/s
at one, four and eight CPUs. U4 completed 2.20, 7.37 and 10.16.
These are the rates over all six windows, including slow ones.
The [median process rates](../../../experiments/bursts/RELEASE.md)
answer a different question. The guest had 161 stolen ticks in 29,451
across the affinity runs. Its threads shared the allowed CPUs with
each other and could experience OS or host interference.

* Going from four to eight on U1, CPU per job rose 469 → 634 ns,
  while median p99 fell 12.14 → 8.65 µs. Relative to one CPU, U1
  achieved 3.85× throughput and U4 4.61×. Tokio achieved 1.05×.
* The gap between U1's elapsed time and ideal eight-way scaling was
  58.90 ns per job. Additional user CPU accounts for 23.92 ns of
  that gap and system CPU for 0.69 ns. The remaining 34.28 ns
  reflects unused capacity by the identity above.
* For external submissions the step went backward. U1 achieved 0.79×
  its four-CPU rate with 1.24× the CPU per job and 1.84× the p99.
  U4 achieved 0.77× the rate with 1.27× the CPU and 2.13× the p99.

The [84 four-to-eight comparisons](steps.csv) also report the minimum
and maximum after dropping each of the six scheduler orders in turn,
using the same omission at both widths. The guest chain rate ratio
ranged from 1.04 to 1.22 on U1 and 1.31 to 1.43 on U4. The omissions
overlap and are a sensitivity check. Width order was fixed. These
ranges do not bound systematic changes between windows.

## Replay

Run these commands here from a checkout that contains the original
[measurements](../../../evidence/measurements) and the [guest
series](../../../experiments/bursts/comparison-pinned.csv). Python's standard library
is sufficient.

```sh
python3 -B -m unittest
python3 -B derive.py --check
```

The script validates all six orders, trial counts, fixed inputs and
checksums, then checks the cost identity before rounding. The [189 original
settings](scaling.csv) and [63 guest settings](driver.csv) include raw costs per job in ns, switches per job,
mean equivalent cores, million jobs/s, and latency percentiles in ns.
`speedup`, `cpu_ratio` and the latency ratios use that implementation's
one-CPU run. `vs_stock_one` and `vs_stock_same` compare throughput with
Tokio at one and N CPUs. The matching `_cpu` columns compare CPU per job.
User share extrema are populated only if CPU increased in every trial.
