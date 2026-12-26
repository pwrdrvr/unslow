# Comparing adjacent group sizes

[Full medians](width.md) · [3,132 processes](width.csv) ·
[inputs and binaries](width.json) · [Linux guest](width-host.txt) ·
[first-batch diagnosis](README.md) · [follow-up on cheap groups](INCREMENTAL.md)

For a producer that posts 128 costly children, one more child used to
change the dispatch policy from several helpers to one 64-task transfer.
That helper owns nearly half the work. Recruiting more workers to finish
the remaining tasks cannot shorten its share.

We compared [`8ee527d`](https://github.com/pwrdrvr/unslow/tree/8ee527d13ee0926f9bf3de7b4db46e02208e2331)
with [`5284680`](https://github.com/pwrdrvr/unslow/tree/5284680a6598fc154cdeceeb23832a4c813dadcb)
and stock Tokio 1.55.0. The second revision lets a producer wait for a
measured group of up to 64 entries per participating owner, capped at
eight owners. A sustained producer can dispatch blocks before it returns.
For a fresh group, if the first two turns are short, two more help
distinguish a cheap group from alternating work. The owner observes the
elapsed time including preemption. See [scheduler details](../../docs/runtime.md).

## Results

The rows below read **before / after / Tokio**. U1 uses eight workers on
an unrestricted eight-vCPU guest. The median for each column comes from
six processes. Tails measure ordered collection by the parent and include
any delay behind earlier joins. Widening a group changes the number of
windows and the length of the final partial window. Compare engines at
a given width before comparing adjacent widths.

| Cost and width | Process CPU ns/job | Thousands of jobs/s | p99 µs |
| --- | ---: | ---: | ---: |
| Tiny 128 | 350 / 263 / 636 | 3232 / 3977 / 2978 | 48 / 38 / 44 |
| Tiny 129 | 361 / 273 / 622 | 3114 / 3800 / 2776 | 48 / 43 / 52 |
| Tiny 512 | 377 / 266 / 745 | 3931 / 3914 / 2526 | 120 / 103 / 185 |
| Tiny 513 | 370 / 384 / 776 | 4037 / 3837 / 3000 | 98 / 105 / 148 |
| Medium 128 | 1605 / 1560 / 2266 | 1073 / 1148 / 1596 | 155 / 134 / 70 |
| Medium 129 | 1620 / 1611 / 2286 | 1114 / 1101 / 1600 | 136 / 168 / 76 |
| Medium 512 | 1549 / 1544 / 2008 | 2206 / 2277 / 2075 | 296 / 268 / 302 |
| Medium 513 | 1506 / 1514 / 1949 | 2287 / 2455 / 2169 | 224 / 248 / 231 |
| Medium 768 | 1427 / 1403 / 1921 | 2358 / 1894 / 2278 | 370 / 441 / 252 |
| Costly 128 | 19465 / 19585 / 19692 | 347 / 343 / 347 | 439 / 433 / 372 |
| Costly 129 | 19194 / 19400 / 19641 | 105 / 342 / 348 | 1742 / 426 / 367 |
| Costly 512 | 18886 / 19334 / 19379 | 233 / 366 / 380 | 3730 / 1719 / 1310 |
| Costly 513 | 19194 / 19295 / 19054 | 219 / 357 / 387 | 3705 / 1854 / 1270 |
| Alternating 129 | 9535 / 10437 / 10272 | 207 / 601 / 597 | 640 / 238 / 215 |
| Paused 129 | 1181 / 1018 / 742 | 79 / 80 / 80 | 1642 / 1643 / 1604 |
| Paused 513 | 512 / 621 / 933 | 304 / 301 / 302 | 1659 / 1674 / 1605 |

- Costly-129 throughput tripled for about 1% more CPU. With four owners
  it rose from 102 to 195 thousand jobs/s. Alternating-129 gained 2.9×
  throughput at eight owners with 9% more CPU. At that width the new
  costly and alternating cases still had higher p99 than Tokio.
- Tiny-128 used 25% less CPU per job and ran 23% faster. It also exposed
  a different boundary. At 512 the median number of moves was 1,438,
  and at 513 it was 56,896. CPU per job went up 44% between these
  adjacent widths. At four owners the corresponding jump came at 257.
- The regression at medium-768 matters too. Throughput fell 20% and
  p99 increased 19% even though process CPU per job went down slightly.
  The median occupancy fell from 3.3 to 2.7 CPU equivalents.
- One simulated sleep per full group held wall time close to the imposed
  floor. It could coexist with a large increase in CPU, especially at
  513. A separate blocked-parent test measures actual progress without
  relying on throughput to reveal stalls.

## How to repeat it

The [runner](boundaries.py) uses the same six engine permutations as
the [earlier study](README.md). There are 87 settings in each of U1 and
U4. Both use stock controls with one Tokio worker per budget unit. The
seven standard controls run at 1, 4 and 8. New cases use four and eight
owners. The medium workload at width 512 is the standard `skew` row.
Each triple includes its own adjacent stock measurement.

The paused variant inserts a 1.5 ms thread sleep in the child at index
`width / 2` within each fanout window. The last, partial window may have
no such child. It uses 4,096 jobs with 16 arithmetic rounds and checks
the same expected checksum at every width. The runner also checks that
p99.9 covers at least the requested pause. That control deliberately
blocks a poll and does not model a cooperative async timer.

From a full clone, use a fresh output name and build directory. The
runner supports `--trial 1` through `--trial 6` on the same output to
split a run across command time limits. It verifies prior rows and the
executables before appending each subsequent trial. We used those six
commands on one continuously running guest. Replaying the CSV needs
only Python and the checked-in source.

```sh
python3 -B experiments/bursts/boundaries.py --out target/check.csv > check.md
python3 -B experiments/bursts/boundaries.py --trace target/check.csv
python3 -B experiments/bursts/boundaries.py --summary experiments/bursts/width.csv \
  | diff - experiments/bursts/width.md
```

The Linux run retained all rows. Guest-wide steal accounted for 2,837
of 220,050 ticks (1.29%). Across the six repetitions of some individual
settings it reached 6.5%. These ticks cover all vCPUs across whole
subprocesses. This is an unpinned VM measurement. Small differences and
the longest waits are sensitive to host scheduling.

## Across settings

The purpose of this grid is to put weight on problem cases. A total
across these rows is not a forecast for a production mix. The simple
count compares independent medians with strict inequalities on CPU and
rate. The screen also imposes margins and tail checks defined in the
[full report](width.md). Each column uses the 87 settings for that pool.

| New scheduler vs | Lower CPU and higher rate | Both in all six pairs | Screen wins / losses / other |
| --- | ---: | ---: | ---: |
| U1 vs earlier U1 | 42 | 6 | 5 / 26 / 56 |
| U4 vs earlier U4 | 35 | 4 | 6 / 35 / 46 |
| U1 vs Tokio | 41 | 24 | 23 / 50 / 14 |
| U4 vs Tokio | 36 | 19 | 21 / 49 / 17 |

The mix matters. In the 21 standard settings, U1 had lower median CPU
and higher median throughput than Tokio in 19. For nested chains at
1 / 4 / 8 it used 405 / 477 / 499 ns per job versus 410 / 1,702 /
2,590. Throughput was 2.47 / 7.89 / 12.01 million jobs/s versus
2.44 / 2.38 / 2.90. At budget one, socket echo charged 44,092 ns/job
versus 4,822. The one-owner driver and worker can run on different vCPUs.

## Kernel and code generation

In tiny-128 on eight owners, actual moves went from 32,768 to a median
of 542. Context switches fell from 1,090 to 82. The corresponding separate
`strace` replays counted 4,178 → 133 whole-process futex calls. For costly
129, more helpers became active and switches rose from 220 to 380. See
[before](width-before-calls.csv) and [after](width-after-calls.csv). The
tracer perturbs scheduling, so traced call counts cannot establish timing
or dynamic counts during the untraced benchmark.

The [earlier](width-before-native.csv) and [later](width-after-native.csv)
linked x86-64 code have the same 133 instructions in `Lane::push` and
123 in `Lane::retire`. `Core::after_poll` grew from 129 to 212 instructions.
The new `Core::distribute` includes four static integer division sites,
two explicit locked instructions and four memory exchanges. It runs
on selected groups. Counts include alternative branches and describe
only the named machine-code bodies. For reproduction, use the same
`objdump` command as in [the original study](README.md) with your
output stem in place of `my-waves`.
