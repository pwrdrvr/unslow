# When a pressure split leaves a child behind

[Policy](../../docs/runtime.md) · [Seven progress cases and a reversal check](../../tests/rescue_lease.rs) · [Runtime change](https://github.com/pwrdrvr/unslow/commit/af564420bda4599733a58326b24287c29e12b94d)

A parent spawns two children and waits inside a single poll. A pressure
split sends the first child to a helper and leaves the second queued
behind the parent. The old scheduler would ignore both queues for the
entire transfer cooldown, even after observing a stalled parent and an
idle helper. The same problem affected a second blocked poll on a
reserve.

**Keep the direction of a transfer. Allow a stalled sender to finish
sending.** After observing the same poll for the stall threshold, the
coordinator can rescue the remaining work once the shorter of the
threshold and cooldown has elapsed since the last transfer. At the
defaults these are 500 µs and 1 ms. A producer continuing to send batches
restarts the latter check. A drained receiver, a stalled receiver with
a free local reserve, or a receiver observed making progress can help
during the lease. Only a local reserve can take over a recent receiver's
queue without waiting for the inter-owner cooldown to expire.

Changing the driver within one lane preserves its transfer history.
The coordinator still prefers idle capacity to busy helpers, rechecks
the source poll under lock, caps transfers at 256 and leaves a recent
donor out of the destination list. No sleeping worker searches for
tasks. The policy adds no task timestamps or new locks. There is no upper
bound on OS scheduling delay, and a running poll cannot be moved.

## What we checked

The public tests use a deliberately long 20-second cooldown with a
40 ms stall threshold. The assertions require progress before the
blockers release, or require that the old donor **does not** take back
the work. A separate test checks exact time boundaries without sleeping.

| Schedule | Previous | Updated |
| --- | --- | --- |
| Second child needs the only, now idle, receiver | Timed out | Passed |
| A fresh third owner is available | Timed out | Passed |
| The donor has a local reserve | Timed out | Passed |
| The receiver blocks with work for its own reserve | Timed out | Passed |
| Two drivers on one owner block, a third can run | Timed out | Passed |
| A local handoff uses the last spare, another lane is idle | Timed out | Passed |
| The original receiver keeps yielding while the second child waits | Timed out | Passed |
| A recent donor is idle and the receiver blocks without a spare | No reversal | No reversal |

The earlier release was [28f3003](https://github.com/pwrdrvr/unslow/tree/28f300332c4453e83c3d7c463aeb107b4860bf14).
On Linux x86-64 with Rust 1.97.1 all eight tests passed in 100
consecutive release runs after the change. The scheduling and existing
rescue suites each passed another 40 runs. The full default, Tokio and
all-features runs passed 123, 153 and 163 tests respectively.

## Start latency and useful work

One eight-vCPU guest ran the unchanged [regression workload](../../regression/src/backlog.rs)
with the whole process restricted to the indicated CPU count. Every
wave publishes either 128 or 10,000 measured children and one unmeasured
flush task. The parent spins for 10 ms after publishing. The application
checks each ID, result and execution count. The timers live inside the
children, so ordered joins cannot inflate these start delays.

[Longer runs](final-long.jsonl.gz) contain 20 blocks of 20 waves per
process. Numbers below are **medians of process percentiles** in µs.
U1 has one worker per owner, U4 has three additional reserves per owner.
The last column gives the median change in p99 across **paired** blocks.

| Children | Owners | Pool | Tokio p99 | Earlier p99 | Updated p99 | Earlier p99.9 | Updated p99.9 | Paired p99 |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 128 | 4 | U1 | 81 | 1556 | 943 | 1557 | 943 | −39.5% |
| 128 | 4 | U4 | 81 | 1598 | 966 | 1599 | 967 | −38.8% |
| 128 | 8 | U1 | 77 | 1572 | 955 | 1572 | 958 | −39.8% |
| 128 | 8 | U4 | 77 | 1615 | 991 | 1616 | 992 | −37.8% |
| 10,000 | 4 | U1 | 41 | 142 | 128 | 1299 | 828 | −7.7% |
| 10,000 | 4 | U4 | 41 | 151 | 367 | 1290 | 827 | −16.9% |
| 10,000 | 8 | U1 | 65 | 1183 | 732 | 2231 | 1136 | −38.6% |
| 10,000 | 8 | U4 | 65 | 1184 | 711 | 1328 | 937 | −39.6% |

At four owners and 128 children, U1 starts at or above 1 ms fell from
25,630 to 312 of 51,200. On U4 the count fell from 25,600 to 1,121.
Tokio had 128. The median CPU cost per job changed by less than 1% in
each row, including the parent's fixed spin. This is evidence about
**rescue latency**, with much lower latency still possible in Tokio.

The [singleton](final-singleton.csv) is a different case. A parent
blocks on a channel immediately after one spawn. Before the 20 ms receive
timeout, U1 delivered 100/100 at budgets 2, 4 and 8 and U4 did so at
1, 2, 4 and 8. Tokio and single-worker U1 delivered zero in their
respective settings. The [earlier scheduler](base-final-singleton.csv)
had the same success counts. Receipt by the caller and elapsed time
from submission to the start of a child are separate observations.

## Why the long runs and duplicate controls matter

At 10,000 children, 80 late jobs per wave account for only 0.8%. A
small change in the number held up can move p99 between two groups.
For four-owner U4 the two process medians and the median paired change
went in opposite directions. In 12 of 20 paired blocks the new p99
was lower, although its process median was higher. In the [short
screen](final.jsonl.gz) four-owner U1 p99 was 72% worse by paired
change, while p99.9 fell 35%. Neither p99 direction is reliable here.

We reran this four-owner U1 case in 36 blocks with three processes
per block. Two ran the **same earlier binary**. Every ordering occurred
six times. Here are the paired median changes.

| Study | Pair | CPU/job | p99 | p99.9 |
| --- | --- | ---: | ---: | ---: |
| [Intermediate](reserve-repeat.jsonl.gz) | Identical baselines | +0.1% | +46.0% | +2.2% |
| Intermediate | Update vs first baseline | +0.2% | −10.3% | −28.8% |
| Intermediate | Update vs repeat baseline | +0.0% | −26.4% | −37.4% |
| [Final](final-repeat.jsonl.gz) | Identical baselines | +0.05% | −11.3% | −0.5% |
| Final | Update vs first baseline | −0.5% | −10.9% | −37.9% |
| Final | Update vs repeat baseline | −1.0% | +6.7% | −37.6% |

p99.9 improved in 33 and 30 of the 36 final comparisons respectively.
The magnitude of the p99 variation is an argument for reporting full
pairs and threshold counts alongside process medians. No launch was
discarded.

## Alternatives, controls and limitations

Each short screen covered eight backlog profiles, 1/2/4/8 owners, five
arms and ten balanced orderings. Each longer study ran the two spin
profiles at 2/4/8 owners, 20 rounds and 20 balanced blocks. Arms were
Tokio from the earlier release, then earlier and changed U1 and U4 in
rotating order. Each variant has its own comparison with the same
baseline. The guest and its load can change across sessions.

| Policy tested | Records | Decision |
| --- | --- | --- |
| [Immediate follow-up](immediate.patch) | [1,600](immediate.jsonl.gz) | Rejected. A producing poll can resemble a blocked poll. At eight owners with reserves, 10,000-child p99 rose 239% and CPU cost rose 6.5%. |
| [Wait since the last transfer](quiet.patch) | [1,600](quiet.jsonl.gz) + [600](quiet-long.jsonl.gz) | The same p99 rose 33% in the screen and fell 38% in the longer run. A receiver could still strand its own children. |
| [Allow a receiver's local reserve](reserve.patch) | [1,600](reserve.jsonl.gz) + [600](reserve-long.jsonl.gz) + [108](reserve-repeat.jsonl.gz) | Five progress cases fixed. Two further cases failed, a busy helper and a second stall after a local takeover. |
| [Preserve actual transfer direction](../../src/scheduler.rs) | [1,600](final.jsonl.gz) + [600](final-long.jsonl.gz) + [108](final-repeat.jsonl.gz) | All seven progress cases fixed. Preserve anti-reversal and a quiet interval after transfers. |

The final long study recorded 113 steal ticks in 113,025 machine
ticks, affecting 105 of 600 processes. The final short screen recorded
118 in 50,441. The two-owner cases still have long waits. In the short
screen, two-owner U4 p99 grew 28% for the stalled producer. In the long
run it fell 14%. This change cannot guarantee service when workers are
unavailable or prevent a CPU-bound poll from looking blocked.

We also ran the seven standard fixed-work profiles in adjacent AB/BA
order, six pairs per configuration, restricted to the indicated CPUs.
The [final comparison](final-pairs.csv.gz) has 36 of 42 CPU medians of
paired changes within ±5%. At eight cores injection CPU changed −10.0%
on U1 and +9.3% on U4, with rate +14.9% and −12.6% respectively.
Eight-core skew p99 increased 58% on U1 and 38% on U4. Four and eight
of those twelve processes respectively recorded some guest steal. This
is a regression screen with mixed outcomes. The [intermediate
comparison](reserve-pairs.csv.gz) had 39 of 42 CPU changes within ±5%.

For the 28 matching symbols in the [earlier](base-asm.csv) and
[updated](final-asm.csv) linked x86-64 programs, the static counts
agreed in every column. The updated binary also had a separately
visible `Queue::reserve`. Inlining and control flow can change without
changing these totals. They do not establish equivalent timing.

## Reproduction

On a dedicated x86-64 Linux guest with CPU IDs 0–7, Rust 1.97.1,
Python 3.10 or later, GNU binutils and `taskset`, run from a full
clone. The collected builds used a locked Cargo release profile. The
script exports clean copies and changes only `src/scheduler.rs` between
builds. The released version additionally has documentation in
`src/runtime.rs` and the integration tests. The script refuses to
replace an existing run. Choose `immediate`, `quiet`, `reserve` or `final`.

```sh
bash experiments/rescue/run.sh final
```

For an offline replay, the following commands verify all 8,416 backlog
processes, both 504-process root comparisons, singleton tables, linked
code counts and unchanged test results. The trial reports include user
and system times, switches, transfer counts and start and finish
percentiles. The duplicate check is specific to the four-owner U1 case.

```sh
p=experiments/rescue
python3 -B "$p/test_trial.py"
python3 -B "$p/verify.py"
python3 -B "$p/trial.py" "$p/final.jsonl.gz"
python3 -B "$p/trial.py" "$p/final-long.jsonl.gz" --long
python3 -B "$p/repeat.py" "$p/final-repeat.jsonl.gz"
python3 -B "$p/verify.py" --pairs final
```

To run the progress checks on the current package, use
`cargo test --locked --release --all-features --test rescue_lease`.
To reproduce the earlier failures in a disposable copy, export
`28f3003` and copy only `tests/rescue_lease.rs` from `af56442`.
The [unchanged client instructions](../../compat/tokio/README.md)
cover the separate upstream test suite.
