# Pool checks on one Linux guest

The change to [caller wakeups](README.md) has a separate execution path
from the pools. We reran the [unchanged comparison](../../examples/compare.rs)
to check for regressions and to compare each build with the stock Tokio
included in that executable. The guest offered eight shared x86-64 CPUs.
These results do not replace the separate
[Intel, AMD and Arm comparisons](../platform/README.md).

## Reading the grid

Each process had the same affinity mask as the other processes in its
block. Masks used the first 1, 4 or 8 logical CPU IDs. **U1** provisions
one Unslow worker per CPU. **U4** provisions four, with the same number
of owners and a target of 25% of provisioned workers busy. That is a
target for polling concurrency. All process threads contribute CPU time,
including the submitting thread, coordinator and reactor.

Each of six blocks used two builds and three choices in each build.
Each choice occurred once per position and each ordered pair of choices
occurred once as neighbors across the six orders. Every process warmed
up using one eighth of the fixed work. The [raw rows](pool.csv.gz) cover
756 processes, 143,327,232 checked jobs and 536 guest steal ticks over
72,211 total ticks. No row was dropped.

The [existing rules](../../scripts/results.py) classify a loss first.
More than 5% extra CPU per job, 5% lower rate, 5% higher p99 or 10% higher
p99.9 triggers a loss. Within the latency limits a win requires at least
5% lower CPU per job and 5% higher throughput. Other combines small
differences and tradeoffs. Six blocks cannot establish equivalence.

The table compares **26ab6fb** to its own Tokio 1.55.0 control. The
verdict uses ratios of the six process medians. The count in parentheses
is the number of individual pairs with that verdict. The [full
table](pools.csv) includes per-pair medians, sensitivity to leaving
out each block, the previous build, and U4 compared directly with U1.

| Allowed CPUs | Work | U1 vs Tokio | U4 vs Tokio |
| ---: | --- | --- | --- |
| 1 | Chain | Loss (6) | Loss (6) |
| 1 | Compute | Other (4) | Loss (4) |
| 1 | Fanout | Loss (6) | Loss (6) |
| 1 | Yield | Loss (2) | Loss (5) |
| 1 | Skew | Other (4) | Other (5) |
| 1 | Inject | Win (6) | Win (6) |
| 1 | Echo | Loss (6) | Loss (6) |
| 4 | Chain | Win (6) | Win (6) |
| 4 | Compute | Win (3) | Win (5) |
| 4 | Fanout | Win (6) | Win (5) |
| 4 | Yield | Win (6) | Win (6) |
| 4 | Skew | Loss (5) | Loss (6) |
| 4 | Inject | Win (5) | Win (5) |
| 4 | Echo | Loss (6) | Loss (6) |
| 8 | Chain | Win (6) | Win (6) |
| 8 | Compute | Win (6) | Win (6) |
| 8 | Fanout | Win (6) | Win (6) |
| 8 | Yield | Win (6) | Win (6) |
| 8 | Skew | Loss (5) | Loss (6) |
| 8 | Inject | Win (4) | Win (5) |
| 8 | Echo | Loss (6) | Loss (6) |

Each Unslow configuration won 11 of 21 comparisons by medians. All 11
wins survived each single-block omission. Eight U1 wins and seven U4
wins held in all six pairs. Against U1 directly, U4 had two wins,
seven other results and twelve losses. Neither win survived every
omission. Spare capacity is useful when [polls block](../rescue/README.md).
This panel gives little reason to provision reserves solely for speed.

## What held on a clean rebuild?

The [second 756 launches](rebuild/pool.csv.gz) used the same [binary
hashes](rebuild/pool.sha256), work, masks and orders. They recorded
1,613 guest steal ticks out of 75,160. The [new table](rebuild/pools.csv)
retains every block. The following counts use the same median rules.

| Comparison | First wins / other / losses | Rebuild wins / other / losses | Wins in both |
| --- | ---: | ---: | ---: |
| U1 vs Tokio | 11 / 2 / 8 | 10 / 2 / 9 | 10 |
| U4 vs Tokio | 11 / 1 / 9 | 10 / 1 / 10 | 10 |
| U4 vs U1 | 2 / 7 / 12 | 0 / 6 / 15 | 0 |

Two comparisons with Tokio moved from wins to losses. **Injection on
four CPUs with U1** went from 0.54× to 1.47× Tokio's p99.9. **Injection
on eight CPUs with U4** went from 0.20× to 1.91×. In the second run
both still used under half of Tokio's CPU per job and reached more than
1.6× its rate. These losses reflect the latency limit. The observations
include waiting for earlier handles in each wave.

The eight-CPU chain won all twelve pairs for both configurations.
After the rebuild Tokio reached 1.82 million results per second, U1
7.04 million and U4 8.67 million. At four CPUs the U4 chain won five
of six pairs on the rebuild. Socket echo lost at every width on both
runs. The two runs used the same shared guest.

## Where CPU goes

The chain has 32 independent clients. Each result includes nested
spawn and join work. Each process checks 262,144 results. Here the rate
is millions of useful results per second. CPU is total nanoseconds
per result. Switches cover the measured process window. A move counts
a dequeue on a different physical driver from the recorded placement.
Stock does not expose that Unslow counter.

| CPUs | Engine | CPU | M jobs/s | p99 µs | p99.9 µs | Switches | Moves |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Tokio | 550 | 1.82 | 23.93 | 34.59 | 67.5 | — |
| 1 | U1 | 555 | 1.80 | 31.77 | 56.45 | 67 | 0 |
| 1 | U4 | 585 | 1.71 | 33.70 | 58.69 | 1,085.5 | 0 |
| 4 | Tokio | 3,812 | 1.05 | 54.95 | 69.68 | 167.5 | — |
| 4 | U1 | 815 | 4.50 | 14.36 | 25.01 | 351.5 | 0 |
| 4 | U4 | 797 | 4.49 | 14.47 | 25.02 | 341 | 0 |
| 8 | Tokio | 4,916 | 1.59 | 37.77 | 96.16 | 992 | — |
| 8 | U1 | 831 | 8.31 | 7.67 | 17.37 | 211.5 | 0 |
| 8 | U4 | 773 | 8.76 | 7.19 | 18.20 | 212.5 | 10.5 |

At eight, Tokio's median user and system costs were 4,893 and 25 ns/job.
U1's were 811 and 18. The difference is mostly user time. The median
components and median total are computed separately. U1 also used more
CPU per job at eight than at one, even as it completed more work per
second. Relative performance against the other scheduler and scaling
of the same scheduler answer different questions.

## Where the comparison reverses

- At one CPU U1 fanout used 13.5% less CPU, but p99 rose from 110 to
  192 µs. At p99.9 the direction reversed, from 13.75 ms to 0.24 ms.
  [Submission-order measurements](../fanout/README.md) separate waiting
  for an earlier result from the completion time of the child itself.
- At eight, skewed U1 work used 34% less CPU but took slightly longer,
  and p99 rose from 343 to 604 µs. U1 recorded a median of 56,896 moves
  for 65,536 jobs. A move count alone cannot attribute the delay.
- Socket echo on one CPU took 6.08 µs of CPU per reply on Tokio versus
  10.89 on U1. Median system costs were 5.26 and 8.83 µs. Median switch
  counts were 51 and 63,945.5 per process. [Caller-driven socket
  work](../../compat/tokio/accept/README.md) tests a different setup.

The [before and after comparisons](pool-pairs.csv) use the same engine
on both sides. Results varied in both directions on the shared guest.
For example, eight-CPU U4 chain p99.9 rose 45% in the median pair,
while eight-CPU U4 fanout p99.9 fell 41.5%. Neither comparison was
unanimous. No pool speedup is attributed to the caller change.
