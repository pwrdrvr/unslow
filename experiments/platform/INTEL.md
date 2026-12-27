# Intel Xeon Platinum 8488C

[Host and binary identities](results/intel/machine.txt) · [All CPU sets](results/intel/affinity.txt) · [146 release tests](results/intel/tests.txt)

This x86-64 Linux guest exposed 16 cores and two hardware threads per
core. Rust 1.100.1, LLVM 23.1.5, Ubuntu 24.04.5. The open run allowed
all 32 logical CPUs. The pinned runs used the first hardware thread
of each of 1, 4 or 8 distinct cores. Each group of 378 launches recorded
one guest steal tick. All rows are included.

## Where it works

The following counts use the [same limits](README.md#how-to-read-the-results)
as the earlier comparison. The denominator is 21 workloads and budgets
per row. The CPU and rate column counts any simultaneous improvement
on those two medians. The win test adds magnitude and tail limits.

| Placement | Comparison | CPU and rate | Win | Other | Loss | Wins after any one order omitted | Wins in all six pairs |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Open | U1 vs Tokio | 13 | 11 | 2 | 8 | 11 | 8 |
| Open | U4 vs Tokio | 13 | 10 | 2 | 9 | 9 | 8 |
| Open | U4 vs U1 | 0 | 0 | 13 | 8 | 0 | 0 |
| Pinned | U1 vs Tokio | 14 | 10 | 1 | 10 | 9 | 9 |
| Pinned | U4 vs Tokio | 14 | 10 | 1 | 10 | 10 | 10 |
| Pinned | U4 vs U1 | 9 | 0 | 14 | 7 | 0 | 0 |

**Chain, compute, fanout and yield won at four and eight workers**
for both Unslow configurations in both placements. The following table
uses the pinned U1 and Tokio process medians. A ratio below one is
better for CPU and latency. Higher rate is better. Moves are actual
Unslow dequeues away from the previous placement in the whole workload.

| Work | Budget | CPU ratio | Rate ratio | p99 ratio | p99.9 ratio | Moves |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Chain | 4 | 0.308 | 3.04 | 0.473 | 0.500 | 0 |
| Chain | 8 | 0.164 | 5.83 | 0.186 | 0.378 | 0 |
| Compute | 4 | 0.608 | 1.24 | 0.762 | 0.795 | 3.5 |
| Compute | 8 | 0.502 | 1.54 | 0.579 | 0.651 | 3 |
| Fanout | 4 | 0.279 | 3.54 | 0.301 | 0.342 | 53.5 |
| Fanout | 8 | 0.200 | 4.78 | 0.201 | 0.286 | 36.5 |
| Yield | 4 | 0.402 | 2.23 | 0.490 | 0.739 | 0 |
| Yield | 8 | 0.198 | 4.04 | 0.191 | 0.432 | 0 |
| Injection | 4 | 0.673 | 4.41 | 0.073 | 0.155 | 80 |
| Injection | 8 | 1.298 | 0.83 | 1.267 | 1.332 | 8,400 |

The eight-core chain consumed 4,022 CPU ns/job on Tokio and 661 on U1.
User time was 4,010 and 646 ns/job. System time was 11.4 and 6.2 ns/job.
Context switches fell from 791 to 165 for the 262,144 jobs. The dominant
difference was in user time. At one core the same code cost **520 vs
601 CPU ns/job** and p99 was 23.5 vs 31.0 µs. One-core fanout also lost
on p99, 110 vs 214 µs, even though p99.9 improved from 13.6 ms to
234 µs. All medians are computed independently.

[Open raw rows](results/intel/all.csv) · [1 core](results/intel/pinned-1.csv) · [4 cores](results/intel/pinned-4.csv) · [8 cores](results/intel/pinned-8.csv)

## What to investigate

* With one caller submitting fixed groups of 128 tasks from inside a
  root poll, U1 p99 went from **33 to 586 µs** at four versus eight
  pinned CPUs. Mean CPU use in the median process fell from 1.65 to
  0.45 cores. All 8,400 median moves at eight were overload transfers.
  The same direction appeared with the unrestricted CPU set. That
  association does not establish that transferring work caused the wait.
* The single-owner echo test incurred 62,931 switches on pinned U1
  against 51 on Tokio. System CPU was 6,468 vs 4,040 ns/job. The
  [caller-driven test](../caller/README.md) uses a different topology.
* For a single producer of 512 siblings with arithmetic work, eight-core
  U1 spent 10% less CPU per job but delivered 12% fewer jobs/s and
  p99.9 rose 44%. It moved 56,896 out of 65,536 children at the median.
* In the direct [AB/BA comparison](results/intel/changes.csv) against
  `0d27414`, one-owner fanout cost 1.2% more CPU on U1 and 1.1% more on
  U4, in the median pair. Both lost on CPU in all six pairs. For
  eight-owner compute U4 saved 2.0% in the median pair, with all six
  using less CPU. These effects are smaller than many comparisons
  against Tokio.

## How many of the slow observations require a move?

None of the six eight-core U1 runs had a stall move, delay move or
driver handoff. Every child ran once. At least **55,397 children per
run were dequeued on their original placement and observed at or above
the process median**. This counts final placement. It cannot establish
that a queue entry was never in transit.

The [rank calculation](../../examples/compare.rs) takes observation
65,536 of 131,072 for p50. At least 65,537 observations reach that
time, ties included. Subtract even the largest move total, 10,140,
for the lower bound. At width 128 at least 513 distinct waves are
needed to contain those observations. The caller joins every child
before starting another wave. A batch transfer can involve only one
wave. This gives a second bound that also covers a slow sibling.

| Trial | p50 µs | Exports | Minimum waves with no export and at least one observation ≥ p50 | Minimum such observations in those waves |
| --- | ---: | ---: | ---: | ---: |
| 1 | 294.639 | 624 | 0 | 0 |
| 2 | 272.516 | 522 | 0 | 0 |
| 3 | 284.742 | 611 | 0 | 0 |
| 4 | 277.498 | 510 | 3 | 257 |
| 5 | 266.751 | 497 | 16 | 1,921 |
| 6 | 275.401 | 501 | 12 | 1,409 |

Zero means this bound is uninformative. Earlier waves can still affect
worker readiness. One late child can hold up many ordered joins.
Run `python3 -B experiments/platform/audit_runs.py injection` for all
rows. It also bounds elapsed time in waves by summing the increase
from each percentile to the next times the minimum number of waves
at that higher threshold. This avoids counting overlapping intervals twice.

## When extra workers and placement matter

In the [blocked parent test](results/intel/rescue.csv) the single Tokio
worker and the single U1 worker got 0 of 100 replies before the 20 ms
fuse. U4 at a budget of one got all 100, with a p99 of 1.19 ms from spawn
to child start. At budgets 2, 4 and 8, U1 and U4 both got 100/100 in
each case. Tokio got 0/100 in these specific runs. The test deliberately
blocks a worker immediately after submitting a child. The fourfold
provisioning helps when there is no available worker to rescue that child.
No ordinary throughput setting cleared the win threshold for U4 vs U1.

[Independent submissions](results/intel/requests.csv) use a producer
outside the root poll. At four workers and ten waves of 10,000 short jobs,
paired CPU fell 83.8% and p99 fell 80.8% against the earlier build.
Against Tokio, CPU fell 30.4%, rate rose 44.2% and p99 fell 28.7%.
Voluntary switches were higher than Tokio in all six, with medians
of 3,387 and 370. Lower CPU does not require fewer switches.

[Forced conversation splits](results/intel/peers.csv) separate the final
pair of eight in advance. At 200,000 replies each, median elapsed was
1,257 ms on the previous release, 1,302 ms with peer recovery disabled
on the new release and **95 ms** enabled. The last pair exchanged a
median of 155 remote replies with recovery enabled, against 200,000 in
each control. In the one-pair async-to-sync case a further stall rescue
was needed after the handback. See [the mechanism and its limits](../peers/RECOVERY.md).

## What the counters mean

The [calibration](results/intel/calibrate.csv) recorded 200,000 calls
to the OS yield primitive, 26 ms of system CPU and zero context
switches in that window. The idle eight-worker controls each recorded
one switch and under 50 µs of CPU over half a second. Neither observation
provides a syscall count for the main timings.

The [generic](results/intel/generic.csv) and [native](results/intel/native.csv)
release binaries shared 27 matched symbol names. Static counts were
6,858 and 6,842 instructions, 100 and 99 explicit lock prefixes, and
30 memory exchanges in each. The single lock-site difference was
in `Core::new`. `Lane::enqueue` retained eight explicit lock prefixes
and two memory exchanges, including conditional and cleanup paths.
The [previous release](results/intel/previous.csv) has a different
26-body set. Only the generic releases were timed.
