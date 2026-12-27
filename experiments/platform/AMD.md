# AMD EPYC 9R14 on Linux

[Build and machine](results/amd/machine.txt) · [Affinity](results/amd/affinity.txt) · [146 release tests](results/amd/tests.txt) · [Methods](README.md)

**The eight-core chain ran at 17.42 million jobs/s on U1 and 4.11 million
on Tokio.** Both kept more than seven cores busy. Against its own
single-core run Tokio used 7.93 cores for 1.61× the rate. U1 used
7.65 cores for 7.04× the rate. These are ratios of process medians
on `bf21eb7`. The application is an async spawn and join chain.

## Matched work

This c7a.4xlarge exposed 16 physical cores with one thread each on
Ubuntu 24.04.5, Rust 1.100.1. The [open](results/amd/all.csv) matrix
allows the entire guest. The pinned matrices constrain **all** process
threads to [one](results/amd/pinned-1.csv), [four](results/amd/pinned-4.csv)
or [eight](results/amd/pinned-8.csv) cores. They record zero steal ticks
in 66,388 open and 69,854 pinned guest ticks. Coarse tick counters
cannot establish an absence of outside load.

Each row covers 21 settings, six fresh processes per engine and setting.
CPU and rate counts settings improving both medians by any amount. A
[win](README.md#how-to-read-the-results) requires at least 5% on each
and limits on both tail percentiles. U1 has one worker per owner. U4
adds three reserves per owner and has the same normal CPU budget.

| Placement | Comparison | CPU and rate | Win | Other | Loss | Wins after any one order omitted | Wins in all six pairs |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Open | U1 vs Tokio | 16 | 12 | 3 | 6 | 12 | 12 |
| Open | U4 vs Tokio | 16 | 12 | 3 | 6 | 12 | 12 |
| Open | U4 vs U1 | 11 | 6 | 14 | 1 | 4 | 0 |
| Pinned | U1 vs Tokio | 13 | 10 | 3 | 8 | 9 | 6 |
| Pinned | U4 vs Tokio | 13 | 10 | 1 | 10 | 10 | 8 |
| Pinned | U4 vs U1 | 9 | 0 | 16 | 5 | 0 | 0 |

Selected pinned medians in **Tokio / U1 / U4** order. CPU is user
plus system nanoseconds per job. Rate is millions of jobs per second.

| Work | Cores | CPU | Rate | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Chain | 1 | 391 / 404 / 419 | 2.55 / 2.48 / 2.39 | 32.85 / 31.93 / 34.57 |
| Chain | 4 | 1099 / 434 / 427 | 3.63 / 8.92 / 9.10 | 15.56 / 12.02 / 11.68 |
| Chain | 8 | 1932 / 439 / 435 | 4.11 / 17.42 / 15.96 | 12.81 / 5.32 / 4.56 |
| Compute | 8 | 2512 / 1827 / 1820 | 3.13 / 3.55 / 3.90 | 16.42 / 14.60 / 13.68 |
| Fanout | 1 | 285 / 272 / 281 | 3.51 / 3.68 / 3.55 | 94 / 191 / 200 |
| Fanout | 8 | 987 / 285 / 290 | 8.04 / 26.19 / 25.81 | 94.23 / 26.23 / 26.27 |
| Yield | 4 | 241 / 125 / 123 | 16.53 / 30.59 / 31.58 | 5.86 / 6.53 / 6.51 |
| Skew | 8 | 1938 / 1706 / 1702 | 2.56 / 2.41 / 2.43 | 152 / 183 / 166 |
| Injection | 4 | 724 / 406 / 400 | 3.09 / 4.40 / 4.41 | 32.10 / 21.20 / 20.98 |
| Injection | 8 | 776 / 406 / 407 | 3.05 / 4.34 / 4.30 | 32.88 / 22.31 / 21.64 |
| Echo | 1 | 14674 / 24368 / 24684 | 0.068 / 0.041 / 0.041 | 507 / 1830 / 1902 |

* **Cost of the chain.** At eight cores, median user time per job fell
  from 1,922 to 417 ns on U1. System time went from 11 to 19 ns.
  Process switches fell from 294.5 to 124.5, and the median U1 process
  recorded zero moves. The saving is in user time. These data alone
  cannot identify the instructions responsible.
* **Latency reversals.** At one core fanout p99 doubled on U1 while
  p99.9 fell from 11.38 ms to 234 µs. Joins are observed in submission
  order. At four cores yield nearly doubled rate but exceeded both tail
  limits. At eight cores skew used 12% less CPU on U1, delivered 5.7%
  less throughput and raised p99.9 from 164 to 707 µs.
* **Socket handoff.** Single-core echo recorded 52 switches for Tokio
  and 64,538 for U1. The separate driver is expensive here. The
  [caller-driven experiment](../caller/README.md) has different
  scheduling semantics and remains a separate comparison.

## External requests and displaced peers

The main injection workload submits 128 tasks inside each application
poll that starts a wave. Eight cores delivered about the same rate as
four on U1. Two of six eight-core U1 processes recorded 16 moves each,
the others zero. There was no [Intel-sized delay](INTEL.md).

In the [width study](results/amd/waves.csv) halving the group cap to 16
at width 128 raised U1 CPU by 29.2% at four and 25.5% at eight. It
reduced rate by 11.0% and 10.5%. At eight the smaller cap raised CPU
and cut rate for 11 of 12 widths. The exception was width 31. The
[interval study](results/amd/intervals.csv) kept 131,072 jobs. At
eight, U1, threshold 32, coordinator intervals of 100, 250 and 500 µs
gave median elapsed times per wave of 29.5, 30.0 and 29.5 µs. Threshold
64 gave 29.0, 29.3 and 29.0 µs. The sampled interval alone does not
predict wave time here.

[Requests outside a root poll](results/amd/requests.csv) exercise a
different path. For ten waves of 10,000 submissions at eight workers,
`0d27414` to `bf21eb7` moved median CPU from 5,130 to 737 ns/job.
Median voluntary switches fell from 100,538 to 4,608, system time
from 242 to 15 ms and p99 from 15.80 to 3.16 ms. The
[whole release comparison](results/amd/changes.csv) has 36 of 42
paired median CPU changes within 5%. At four workers the yield result
went in opposite directions, +19.1% CPU on U1 and −11.3% on U4.

The [forced split](results/amd/peers.csv) at eight lanes and 200,000
rounds isolated peer recovery on one version. With recovery disabled
and enabled, median wall time was 1,665 and 57 ms, and CPU per operation
was 1,275 and 278 ns. The synchronous and mixed controls kept zero
handbacks, with times near 23 ms. The forced split estimates the cost
of a particular failure mode. Its frequency in applications remains
workload dependent.

## Earlier regression lab against this release

[All 432 processes](results/amd/revisions.jsonl) compare `d5813d4` and
`bf21eb7` using the unchanged public application, locked dependencies,
four distinct cores, scale 0.10, seed 261254 and eight balanced blocks.
The two binaries both contain a Tokio control. Their order reverses
between blocks. Replay checks all 72 matched groups. The 38 and 40
recorded source hashes agreed with the Git objects for their respective
releases. Across the 144 group windows, zero of 12,262 guest ticks
were steal ticks.

Values are medians of eight paired percentage changes for U1.
Negative values mean less cost or lower latency. The stock comparison
uses the Tokio arm beside `bf21eb7`.

| Application | CPU vs earlier | Wall vs earlier | p50 vs earlier | p99 vs earlier | CPU vs stock | Wall vs stock | p50 vs stock | p99 vs stock |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Chain | −1.1 | −1.1 | −1.9 | 0.0 | −58.6 | −35.8 | +20.5 | −79.0 |
| Lanes | −41.0 | −43.6 | −15.0 | −42.0 | +34.6 | +93.1 | +65.5 | +60.0 |
| Mutex | −4.2 | −3.5 | +0.4 | −3.6 | −79.7 | −65.1 | −59.5 | −59.2 |
| Blocking | −0.3 | +0.2 | −0.1 | −1.9 | −16.8 | −2.4 | −2.1 | +3.5 |
| Remote idle | −73.7 | −67.3 | −74.3 | −60.7 | −50.3 | −51.2 | −59.2 | −35.8 |

Chain p50 was 540 ns before and 530 ns after, against 440 ns in the
matching stock control. The lane result is still a loss. U4 used 2.6%
less CPU than its previous release on lanes but raised p50 by 71.7%.
The four other remote cases and all comparisons, including the two
Tokio binaries, are emitted by `lab.py`. The lab's chain, the root
chain and the forced split have different work and observation points.

## Rescue, kernel and code generation

In [100 measured singleton rescues per configuration](results/amd/rescue.csv),
U4 delivered the reply before the 20 ms fuse in every round and U1 did
so at budgets 2, 4 and 8. U1 at one and all four stock configurations
missed all 100. The parent blocks inside its poll. U4 recorded 100
reserve handoffs at each budget, with child start p99 of 0.91–1.22 ms.
This probe cannot bound worst-case scheduling latency.

[Calibration](results/amd/calibrate.csv) recorded one switch for 200,000
OS yields despite 109.9 ms in system time. Each half-second idle control
used 33–38 µs of CPU and recorded one switch. The Linux usage counters
do not include syscall totals.

The 27 common [generic](results/amd/generic.csv) and [native](results/amd/native.csv)
linked bodies contained 6,858 and 6,810 instructions respectively,
100 and 101 explicit locked sites, 30 memory exchanges and 24 integer
divides in each. The additional locked site is in `Core::new`. Both
`Lane::push` bodies have three explicit locks and three memory exchanges.
These are static sites. Only the ordinary release binary ran timings.

## Replay

Run the [main commands](README.md#replay) with `--hosts amd`. To
recreate the three extra series in the same clean checkout at `7f43ac7`,
run `bash experiments/platform/lab.sh` after affinity, then `waves.sh`
and `intervals.sh` from the same script directory after native inspection.

```sh
p=experiments/platform
d=$p/results/amd
python3 -B "$p/lab.py" "$d/revisions.jsonl"
python3 -B "$p/waves.py" "$d/waves.csv"
python3 -B "$p/intervals.py" "$d/intervals.csv"
python3 -B experiments/peers/recovery.py root "$d/changes.csv"
python3 -B experiments/admission/cases.py --platform "$d/requests.csv"
```
