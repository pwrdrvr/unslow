# Sharing a little more work at a time

[Six-order medians](followup.md) · [3,348 raw processes](followup.csv) ·
[revisions and input hashes](followup.json) · [host](followup-host.txt) ·
[previous study](BOUNDARIES.md) · [diagnosis and fix for the first batch](FRESH.md)

The previous scheduler moved most of a group when one more cheap child
took its width from 512 to 513 on eight owners. We changed the amount of
work held locally when recent measurements indicate that the group is
cheap. The new scheduler can make several smaller offers. After a wide
transfer it samples the remaining work to detect a change in service cost.
[Implementation](../../src/scheduler/burst.rs) and [rules](../../docs/runtime.md).

We compared `5284680` with `98ea057` and stock Tokio 1.55.0 using the
same [adjacent-width workloads](BOUNDARIES.md). We added three tiny cases
at 320, 576 and 768 to test the transition beyond the waiting limit. The
table reads **before / after / Tokio**. U1 has one worker per CPU budget
unit. Each number is a median of six warmed processes in an unrestricted
eight-vCPU Linux guest. p99 includes ordered collection by the parent.

| U1 case | Budget | CPU ns/job | Thousands of jobs/s | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Tiny 256 | 4 | 277 / 275 / 1001 | 3788 / 3795 / 2345 | 69 / 63 / 97 |
| Tiny 257 | 4 | 378 / 275 / 1102 | 3695 / 3812 / 2244 | 64 / 72 / 102 |
| Tiny 320 | 4 | 391 / 337 / 700 | 3747 / 3675 / 3001 | 72 / 78 / 115 |
| Tiny 512 | 8 | 292 / 270 / 962 | 3627 / 3878 / 2240 | 121 / 114 / 185 |
| Tiny 513 | 8 | 406 / 295 / 906 | 3544 / 3606 / 2530 | 155 / 118 / 169 |
| Tiny 576 | 8 | 387 / 333 / 929 | 3939 / 3600 / 2450 | 123 / 127 / 196 |
| Tiny 768 | 8 | 400 / 351 / 760 | 3927 / 3853 / 2686 | 200 / 154 / 232 |
| Medium 768 | 4 | 1418 / 1543 / 1788 | 1964 / 1744 / 1817 | 420 / 420 / 339 |
| Medium 768 | 8 | 1523 / 1504 / 1987 | 1692 / 1937 / 2168 | 592 / 417 / 293 |
| Costly 128 | 8 | 20796 / 20666 / 20151 | 308 / 295 / 333 | 538 / 1219 / 390 |
| Costly 129 | 8 | 20461 / 20285 / 20527 | 313 / 327 / 331 | 481 / 418 / 394 |
| Costly 512 | 8 | 19806 / 20324 / 19632 | 365 / 361 / 371 | 1316 / 1489 / 1371 |
| Costly 513 | 8 | 19359 / 19776 / 19691 | 343 / 330 / 373 | 1744 / 2021 / 1350 |
| Alternating 129 | 8 | 10955 / 11167 / 10840 | 549 / 538 / 546 | 271 / 284 / 456 |
| Paused 129 | 8 | 1257 / 1217 / 908 | 79 / 79 / 79 | 1663 / 1648 / 1625 |
| Paused 513 | 8 | 725 / 540 / 1101 | 295 / 298 / 298 | 1701 / 1694 / 1624 |

## What changed

- At 513 tiny children, U1 on eight owners spent 27% less CPU per job.
  Cross-worker dequeues fell from 56,896 to 1,486 and switches from 962 to
  86. At 257 on four owners CPU also fell 27%, though p99 rose by 8 µs.
- Retaining more work on a producer can slow the batch. Tiny 576 on eight
  owners used 14% less CPU but lost 9% throughput. Medium 768 on four
  owners lost both CPU and throughput. The eight-owner case improved on
  both measures, with lower throughput and a longer tail than Tokio.
- Costly 128 on eight owners had p99 above 1.5 ms in three of six
  after runs. Two had zero reported steal ticks. In those two, the
  cross-worker dequeues exceeded twice the batch count by 39 and 38.
  Pure two-task refills would have given an exact match. This is a
  clue about transfer size, and by itself cannot establish causality.
- Nested chains on budgets 1 / 4 / 8 measured 430 / 504 / 581 CPU ns/job
  for U1 against 439 / 2,227 / 2,991 for Tokio. U1 completed 2.32 /
  7.70 / 12.06 million jobs/s against 2.28 / 1.79 / 2.63. At one owner,
  the 32-client TCP exchange used 47,752 ns/job against 5,543 for Tokio.

Across 93 settings per configuration, these are counts of settings with
both lower CPU and higher throughput, then the subset with both in every
pair. The last column also applies the CPU, throughput and tail margins
in the [full report](followup.md). The stress grid deliberately includes
many difficult widths. Each comparison uses the corresponding stock run
within the same trial and pool configuration.

| Comparison | Both by median | Both all six times | Wins / losses / other |
| --- | ---: | ---: | ---: |
| U1 vs prior U1 | 40 | 0 | 4 / 33 / 56 |
| U4 vs prior U4 | 40 | 0 | 5 / 34 / 54 |
| U1 vs Tokio | 44 | 26 | 31 / 45 / 17 |
| U4 vs Tokio | 44 | 32 | 30 / 46 / 17 |

In just the 21 standard settings, U1 improved both median measures over
Tokio in 18 and U4 in 16. Guests can be preempted. The 1,915 steal ticks
out of 229,670 (0.83%) include all virtual CPUs for the entire process.
The highest fraction for a single six-run setting was 10.3% (U4 injection
at eight). No trials were removed.

## System and machine-code checks

The separate whole-process `strace` replays for tiny 513 on U1 counted
3,151 → 274 futex calls. For medium 768 the change went in the opposite
direction, 2,916 → 3,503. Tracing itself can change scheduling. See the
[earlier calls](followup-before-calls.csv) and [later calls](followup-after-calls.csv).
The stock control is in the earlier file.

Static counts from the linked [earlier](followup-before-native.csv) and
[later](followup-after-native.csv) x86-64 programs show that the infrequent
`Core::at_watermark` grew from 87 to 132 instructions. `Core::after_poll`
grew from 212 to 216. Neither added a static explicit lock or memory
exchange site. No other selected body changed length. These counts include
branches that a particular execution can skip.

## Rescue and idle controls

A [separate run](adaptive-rescue.csv) on the same runtime sources used
100 attempts with a 20 ms receive timeout in each cell. The parent
synchronously waits for its own child. With a spare worker, every Unslow
cell received all 100 signals in time, with the child running on a
different worker. The p99 delay from spawn until the child ran was
0.91–1.24 ms. U1 at budget one and the stock controls received zero
signals before timeout. This workload deliberately blocks a poll. The
timeout starts just after submission, so receipt in time does not prove
the parent had actually gone to sleep or guarantee a latency bound.

In the [calibration](adaptive-calibrate.csv), half a second of idle time
at budget eight used 30 µs of process CPU on U1, 26 µs on U4 and 53 µs
on Tokio. Each recorded one context switch. The 200,000 OS yields used
30,611 µs of system time but recorded two switches.

## Replay

Use a fresh output stem with a full Git history. We ran the six trial
numbers in succession on one continuously running VM. The single command
below runs the same sequence. See [the earlier procedure](BOUNDARIES.md)
for the partial-run checks and [machine-code commands](README.md).

```sh
python3 -B experiments/bursts/boundaries.py --followup --out target/repeat.csv > repeat.md
python3 -B experiments/bursts/boundaries.py --followup --trace target/repeat.csv
python3 -B experiments/bursts/boundaries.py --followup --summary experiments/bursts/followup.csv \
  | diff - experiments/bursts/followup.md
python3 -B -W error -m unittest discover -s experiments/bursts
```

To repeat the controls at the measured revision, in a clean checkout of
`98ea057`, build the release examples and run each once.

```sh
cargo build --release --locked --features tokio --example rescue --example calibrate
target/release/examples/rescue 100
target/release/examples/calibrate
```
