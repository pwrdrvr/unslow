# Why an inexpensive Rayon request can use so much kernel time

A 256-step integer calculation needs no parallelism. Calling
`pool.install` from outside a 12-worker Rayon pool for each such request
used **149.92 µs of process CPU per request** on an M2 Max. The caller
already had 8,000 ready requests. Moving that loop inside one outer
`pool.install` brought CPU to **0.48 µs**, including the outer entry and
return. The code inside each request and the number of workers stayed
the same. Both arms use stock Rayon.

This is a test of reusing an already available series. It gives no
reason to delay a live request to assemble a batch. Ordinary serial
execution remains an important control for work this small.

## Repeat of the ten patterns

The first two columns of percentages compare the
[historical M2 screen](../../history/rayon-m2.csv) with this new
external-caller run. They are independent measurements. The paired
changes use **only the new windows**, comparing the outer install to
the external caller within each block. Each entry uses eight fresh
processes per arm. Percentages in brackets give the observed range of
paired CPU changes. Lower cost is better.

| Pattern | Earlier kernel | New kernel | CPU µs external → inside | Paired CPU change | Elapsed change | p99 change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Short request | 86.5% | 88.1% | 149.92 → 0.48 | −99.68% [−99.69, −99.55] | −97.4% | −98.9% |
| Early exit | 80.7% | 84.2% | 156.20 → 29.00 | −81.7% [−86.4, −72.3] | −82.6% | −78.4% |
| Hot iterator | 73.5% | 74.2% | 552.79 → 408.32 | −23.8% [−32.7, −3.2] | −27.5% | −30.9% |
| Intermittent | 72.7% | 75.3% | 2,005.07 → 1,823.61 | −10.8% [−13.0, +25.1] | −2.6% | −13.5% |
| Four jobs × 128 | 71.1% | 75.9% | 857.04 → 674.42 | −21.4% [−44.5, −4.0] | −22.8% | −6.6% |
| Spawn chain | 69.9% | 74.1% | 1,362.53 → 1,352.62 | −2.4% [−17.4, +15.8] | −4.8% | +6.4% |
| Tiny joins | 45.4% | 43.5% | 1,212.07 → 1,120.20 | −7.3% [−19.2, −1.0] | −8.3% | −4.9% |
| Uniform math | 10.6% | 10.0% | 11,893.68 → 11,852.20 | +0.1% [−3.8, +2.7] | +1.8% | −1.5% |
| Scan tree | 3.6% | 3.4% | 11,467.68 → 11,879.04 | −4.8% [−17.5, +28.6] | −2.6% | +0.8% |
| Deep tree | 3.3% | 2.9% | 12,161.56 → 12,354.38 | −3.3% [−30.2, +33.8] | +0.8% | +1.2% |

Only **short request and early exit** cleared all of the
[screening rules](../../README.md#reading-a-report). For early exit,
a split can put a helper immediately at the matching index. Equal answers
can require different numbers of predicate calls. The hot iterator has
a sizable median change but its least favorable CPU comparison saved
only 3.2%. The four-worker [confirmations](../ownership/tables.md)
are a separate series. Even a high kernel fraction on the spawn chain
predicted little benefit from moving the loop inside.

Each CPU number is a median of individual window costs. A ratio of two
medians can differ in size or sign from a median of paired ratios. Elapsed
time includes the entire loop. Latency starts at the inner call. For the
intermittent case the serial gap remains in process CPU and elapsed time.
See [paired.csv](paired.csv) for every metric, order and decision. The
time columns there are ns per operation.

## What the counters can establish

For short requests the median external process used 131.00 µs of system
CPU per operation. An inner request averaged 0.027 µs at the median.
Mach calls fell from 34.38 to 0.023 per operation and switches fell from
8.39 to about 0.001. The outer install changes queue and wake activity,
thread placement and synchronization together. No single counter
isolates the cause.

| Single-thread control | Operations | Mach calls | Unix calls | Switches |
| --- | ---: | ---: | ---: | ---: |
| Empty body | 200,000 | 1 | 1 | 2.5 |
| OS thread yield | 200,000 | 200,001 | 1 | 70.5 |
| Process resource query | 200,000 | 1 | 200,001 | 16.5 |

These are medians of eight windows. Every yield window recorded 200,001
Mach calls and between 53 and 152 switches. Snapshots add calls too.
The historical single yield window recorded 175 switches. An OS yield
can return on the same thread. An async task yielding is another event
entirely. Timings and counts cover all process threads. Never add system
time to a process CPU figure that already includes it.

## Replay

Apple M2 Max, eight performance and four efficiency cores, Darwin 27.3.0,
Rust 1.97.1, release build at [2d106fe](https://github.com/pwrdrvr/unslow/tree/2d106fe613289f4937609cdb36e538a660069a82).
The 12-worker runs and controls used the same isolated machine reservation.
There was no per-thread affinity. The historical and current probes use
different accounting interfaces. See [origins](../../SOURCES.md) and the
[process counters](../../../examples/shared/usage.rs).

Check the retained [capture](m2-kernel12.jsonl) and [controls](controls.csv)
from `regression/` with `python3 -B studies/kernel/derive.py --check`.
To repeat the experiment in a fresh checkout at the measured revision,
run the commands below on a quiet host. The 104 groups contain 184
child measurements.

```sh
python3 -B run.py --build
python3 -B run.py runs/m2-kernel12.jsonl --seed 261229 --blocks 8 --workers 12 --scale 1 \
  --select rayon/short-request rayon/find-middle rayon/hot rayon/burst rayon/four rayon/chain \
           rayon/tiny rayon/uniform rayon/scan-eager rayon/deep 'control/*' --arms rayon session os
python3 -B report.py runs/m2-kernel12.jsonl --basis placement
```
