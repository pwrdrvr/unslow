# How many helpers should a medium batch use?

**Keep the existing 64-task policy for now.** A single producer can
fill a queue with 128 children, of which one block of 64 goes to another
owner. This can leave six of eight workers parked. Two experiments tried
to overlap more work with less waiting. Each found a faster case, at the
cost of more CPU or a slowdown at another width. The alternatives live
only in the [replay script](splits.py).

Each comparison used six permutations of three Unslow builds with the
same job counts, per-index checks and fixed checksums. Each has 540
processes covering ten cases at four and eight owners with U1, plus
eight owners with U4. The [guest](comparison-host.txt) had eight
unrestricted AMD vCPUs. U1 has one physical worker per owner and U4 has
four. The data below use U1 at eight owners and 65,536 jobs with 1,024
arithmetic rounds per child. Switches cover the full timed workload.
The p99 values include ordered collection by the parent.

## Smaller shares after observing service

[Raw trials](ordinary.csv) and [hashes](ordinary.json). At `31bf6da`,
the two alternatives defer the early offer for a previous ordinary
group narrower than the full group limit. After four turns, if service
was ordinary and at least 128 children were submitted, divide the
original FIFO prefix among at most eight participants. The alternatives
use 32 and 16 tasks as the minimum group size for adding a participant.
No transfer can exceed 64 tasks on this path.

| Width | Metric | Original | Minimum 32 | Minimum 16 |
| ---: | --- | ---: | ---: | ---: |
| 128 | CPU ns/job | 1654 | 1874 | 2169 |
| 128 | Thousands of jobs/s | 1083 | 1292 | 1269 |
| 128 | p99 µs | 147 | 122 | 155 |
| 128 | Switches | 1018 | 1918 | 3908 |
| 257 | CPU ns/job | 1610 | 1948 | 1934 |
| 257 | Thousands of jobs/s | 1658 | 1357 | 1503 |
| 257 | p99 µs | 157 | 454 | 550 |

With the 32-task minimum, the width-128 median gained 19% throughput
at a 13% CPU cost. System time rose from 6.4 to 14.8 ms. At width 257,
throughput fell 18% and p99 nearly tripled. The guest reported 884 of
47,171 ticks stolen (1.87%).

## Offer during the producer poll

[Raw trials](early.csv) and [hashes](early.json). At `5ac68ac`, an
ordinary previous group of at least 128 siblings below the full group
limit could justify a new offer when the same producer filled a fresh
queue in the current poll. The alternatives offer 64 jobs at a depth
of 96, or 48 at 80. Both keep 32 jobs locally and can offer again as
the queue grows. This earlier start lets the helper overlap more
of the producer's poll. The guest reported 100 of 42,163 ticks stolen
(0.24%). Compare values within each experiment.

| Width | Metric | Original | Early 64 | Early 48 |
| ---: | --- | ---: | ---: | ---: |
| 128 | CPU ns/job | 1654 | 1658 | 1867 |
| 128 | Thousands of jobs/s | 1074 | 1087 | 1180 |
| 128 | p99 µs | 140 | 144 | 122 |
| 128 | Switches | 941 | 906 | 2248 |
| 129 | CPU ns/job | 1776 | 1574 | 1804 |
| 129 | Thousands of jobs/s | 1005 | 1156 | 1247 |
| 129 | p99 µs | 152 | 127 | 122 |

Early 64 improved the 129 case, barely changed 128 and lost throughput
at 256. At four owners the 129 gain disappeared. Early 48 paid more
than twice the switches at 128. These are exploratory performance
results. The four variants were never enabled in the library.

## What do parked reserves cost?

The [affinity control](comparison-pinned.md) found 820 switches with
four workers on one CPU in the chain test, versus a median of 64.5
with one worker. Only the four-worker pool has a coordinator. To vary
just the coordinator interval, the [driver](interval.py) selects
`Builder::check_interval` before warmup on the same `5ac68ac` binary.
It fixes one owner, four workers, one allowed CPU and the default
500 µs stall threshold. Each setting ran in every position twice.
See [90 processes](interval.csv), [18 blocked-parent runs](interval-rescue.csv)
and the [build hashes](interval.json).

| Interval | Chain checks | Switches | CPU ns/job | Million jobs/s | Rescue p99 ms |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 250 µs | 445 | 945.5 | 544.5 | 1.836 | 1.37 |
| 500 µs | 231 | 526.5 | 496.4 | 2.014 | 1.61 |
| 1000 µs | 123.5 | 306 | 503.4 | 1.986 | 2.30 |

All three settings received 1,200 of 1,200 signals before the 20 ms
timeout. Each p99 here is the median of six child start percentiles.
The 500 µs setting reduced chain CPU 9%, but external injection took
10% more CPU and rescue was slower. The echo case still switched over
64,000 times at every interval. The library retains 250 µs to favor
prompt rescue. Longer intervals can be useful for a single CPU with
reserves when the application tolerates more delay. A fully idle
coordinator parks indefinitely at any interval.

The complete series recorded 55 of 14,586 ticks stolen. An earlier
[preflight](interval-preflight.csv) finished the 90 workload processes
before the reader incorrectly required separate switch categories on
the rescue output. That output only reports a total. After correcting
the reader, the full schedule ran again from scratch. The preflight
remains separate. It agreed on fewer checks and lower chain CPU at
500 µs but found lower injection CPU, reinforcing the need to repeat
small differences.

## Replay

Run from a full Git checkout with Python 3.10 or newer. Source checks
reconstruct the exact experimental Rust files in memory.

```sh
for name in ordinary early; do
  python3 -B experiments/bursts/splits.py "$name" --summary "experiments/bursts/$name.csv" --verify-sources
done
python3 -B experiments/bursts/interval.py --summary experiments/bursts/interval.csv
```

For fresh measurements on Linux, choose unused output stems.

```sh
for name in ordinary early; do
  python3 -B experiments/bursts/splits.py "$name" --out "target/results/try-$name.csv"
done
python3 -B experiments/bursts/interval.py --cpu 0 --out target/results/try-interval.csv
```
