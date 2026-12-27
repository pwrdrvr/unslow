# Graviton3 on Linux

[Machine and binary hashes](results/arm/machine.txt) · [CPU masks](results/arm/affinity.txt) · [146 release tests](results/arm/tests.txt)

**The pinned eight-owner chain used 66% less process CPU per job and
delivered 2.88× the rate of Tokio on U1.** Single-core chain and
fanout both lost under the same [performance criteria](README.md#how-to-read-the-results).
A caller injecting batches of 128 did well here, even at eight owners
where the [Intel run](INTEL.md) slowed down sharply.

This c7g.4xlarge exposed sixteen Neoverse V1 cores, one hardware thread
per core, running Ubuntu 24.04.5 with Rust 1.100.1 and LLVM 23.1.5.
The [open run](results/arm/all.csv) allowed all sixteen. The pinned runs
restricted the whole process to [one](results/arm/pinned-1.csv),
[four](results/arm/pinned-4.csv) or [eight](results/arm/pinned-8.csv)
cores. No guest steal ticks were recorded in 74,577 open and 79,501
pinned ticks. These counters do not measure every source of variation.

## Comparisons

Each row represents 21 applications and budgets. CPU and rate counts
simultaneous improvement of any size on the two medians. A win also
requires magnitude and tail limits. U1 and U4 have the same normal
owner count, with three additional parked workers per owner on U4.

| Placement | Comparison | CPU and rate | Win | Other | Loss | Wins after any one order omitted | Wins in all six pairs |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Open | U1 vs Tokio | 14 | 11 | 1 | 9 | 11 | 11 |
| Open | U4 vs Tokio | 14 | 11 | 1 | 9 | 11 | 10 |
| Open | U4 vs U1 | 6 | 1 | 18 | 2 | 0 | 0 |
| Pinned | U1 vs Tokio | 13 | 10 | 2 | 9 | 9 | 5 |
| Pinned | U4 vs Tokio | 14 | 11 | 1 | 9 | 11 | 11 |
| Pinned | U4 vs U1 | 7 | 1 | 14 | 6 | 1 | 1 |

Selected pinned medians. CPU is nanoseconds per job. Rate is millions
of jobs per second. Each triple is **Tokio / U1 / U4**.

| Case | Budget | CPU | Rate | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Chain | 1 | 853 / 935 / 957 | 1.17 / 1.07 / 1.04 | 31.93 / 42.45 / 44.23 |
| Chain | 4 | 2268 / 1046 / 1068 | 1.76 / 3.76 / 3.63 | 27.56 / 14.55 / 15.42 |
| Chain | 8 | 3149 / 1061 / 1083 | 2.53 / 7.28 / 7.24 | 19.62 / 7.83 / 7.82 |
| Compute | 4 | 3037 / 2217 / 2235 | 1.31 / 1.02 / 1.70 | 35.35 / 37.09 / 24.71 |
| Compute | 8 | 3836 / 2245 / 2251 | 2.07 / 2.50 / 3.48 | 24.97 / 14.72 / 13.89 |
| Fanout | 1 | 526 / 510 / 520 | 1.90 / 1.96 / 1.92 | 148 / 292 / 299 |
| Fanout | 8 | 1646 / 571 / 555 | 4.83 / 13.59 / 13.90 | 152 / 45 / 42 |
| Yield | 8 | 653 / 215 / 181 | 12.20 / 34.77 / 43.22 | 8.07 / 2.12 / 1.95 |
| Injection | 4 | 1436 / 999 / 1000 | 1.45 / 1.66 / 1.66 | 57.62 / 48.37 / 48.02 |
| Injection | 8 | 1827 / 1001 / 998 | 1.37 / 1.66 / 1.66 | 61.57 / 48.46 / 48.22 |
| Echo | 1 | 8572 / 14291 / 14314 | 0.12 / 0.07 / 0.07 | 304 / 1079 / 1111 |

At eight, chain used 7.93 cores on Tokio versus 7.70 on U1. Against
each engine's own one-core rate, this delivered about 2.16× versus
6.81×. Median user time fell from 3,131 to 1,050 ns/job. System time
fell from 22.9 to 11.0 ns/job. The median switch count fell from 567
to 270 over 262,144 jobs, and the median U1 move count was zero.
All medians are computed independently.

**Extra workers helped in specific cases.** Pinned eight-owner U4 yield
beat U1 in all six pairs. CPU fell 15.6% while rate rose 24.3%. Pinned
compute at four owners is a useful counterexample to judging only CPU.
U1 spent 27% less CPU than Tokio but delivered 22% fewer jobs per second.
U1 used 2.26 cores versus U4 at 3.81 and Tokio at 3.99. On skew at eight,
U1 used 35% less CPU and increased throughput by 21%. Its p99.9 rose
from 224 to 709 µs, enough to fail the comparison.

## Injection and queue movement

In the main pinned eight-owner injection group, none of the U1 or U4
launches recorded a dequeue away from original placement. The median U1
rate and p99 changed little between four and eight. At eight, system CPU
fell from 354 to 114 ns/job relative to Tokio and context switches fell
from 13,691 to 4,505. One producer submits waves and collects results
in submission order. Both U1 and U4 used roughly 1.66 cores at both
budgets. Neither scaled with the four extra cores on this client.

Two separate controls used the same CPU masks and all six orders.

* [Width](results/arm/waves.csv) used 65,536 jobs. Halving the root group
  cap from 32 to 16 increased median paired CPU by 6.0–12.3%, reduced
  rate by 5.2–10.3% and raised p99 by 5.6–16.2% across all 24 widths
  and budgets. At eight owners and width 128 it raised p99 by 10.9%.
  The [default binary](results/arm/waves.txt) matches the main executable.
* [Sampling](results/arm/intervals.csv) kept the original 131,072 jobs.
  At eight owners, threshold 32 and sampling intervals of 100, 250 and
  500 µs, U1 processed a wave in 78.29, 77.45 and 76.43 µs respectively.
  The median coordinator check count changed from 349 to 118 to 92.
  Only three of 144 process windows had any moves, with 16 in each.
  Varying the interval did not move wave duration in proportion here.
  The Intel result needs its own controlled test.

## Progress and generated code

With one blocked parent at budget one, [U4 got 100 of 100 replies](results/arm/rescue.csv)
before the 20 ms receive timeout. U1 and Tokio got zero. At budgets two,
four and eight, both Unslow pools received all 100 replies before the
timeout and Tokio received zero. U1's eight-owner p99 child start delay
was 1.16 ms and U4's was 0.90 ms. The parent enters a deliberate blocking
wait after spawning one child. These results do not provide a bound for
arbitrary blocking code.

In the [forced split](results/arm/peers.csv) with eight pairs, enabling
recovery on the same revision took median elapsed time from 1,662 ms to
150 ms and voluntary switches from 405,491 to 779. The median count of
cross-worker replies of the last pair went from 200,000 to 133.5. A
synchronous sender can still require another rescue.

[Generic](results/arm/generic.csv) and [native](results/arm/native.csv)
disassembly matched 27 complete symbols. The generic build had 132
named branches to outlined atomic helpers and no inline LSE sites.
The native build had 132 LSE sites and no such branches. Twenty-four
of the 27 bodies match individually on those counts. `Lane::push` has
six sites in each and `Lane::retire` has four. Matched instruction
totals went from 6,459 to 6,580. Only the generic binary was timed.
These static counts cannot identify every reference-count update or
measure how often a branch executes.

Run the [common replay](README.md#replay) with `--hosts arm` for the
host tables. The two additional commands replay these controls.

```sh
p=experiments/platform
python3 -B "$p/waves.py" "$p/results/arm/waves.csv"
python3 -B "$p/intervals.py" "$p/results/arm/intervals.csv"
```
