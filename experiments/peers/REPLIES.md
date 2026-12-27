# Waiting for a reply or just sleeping?

**Reject the park counter as a trigger.** It confuses an unrelated timer
with a wait for the other task. Measuring reciprocal wakes fixed this
specific failure in two experiments. Letting the receiving task follow
the sender's current worker also reduced long stalls in a separate,
unchanged application. These are experimental patches against
[d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878),
tested on an eight-vCPU AMD Linux guest with Rust 1.97.1.
No worker searches another worker's queues.

## A control that defeats the earlier idea

The [original trial](README.md) found that repeated driver turns could
return a peer right before its caller blocked synchronously. Requiring
intervening parks looked promising. In the new [timer control](exchanges.patch),
a sender still blocks on every reply. It also requests a 100 µs timer
between replies. The timer can cause a real park. The sender still
needs a second worker to make progress.

| Rule | Returns per 256 requests | Additional rescues | Median per-run p99 |
| --- | ---: | ---: | ---: |
| Original placement | 0 | 0 | 146 µs |
| Count intervening parks | 28 | 28 | 1,107 µs |
| Check reciprocal wakes | 0 | 0 | 146 µs |

Each launch forced a split before starting its clock. Counting parks
caused 168 misplaced wakes and 168 extra rescues across the six timer
runs. The variant requiring replies also declined a real opportunity
when an async caller deliberately paced itself with the same timer.
That is a cost of the stricter test. [All cases](results/timer-medians.csv)
· [Endpoint records](results/timer.csv)

## What the two changes measure

* [Replies](replies.patch) considers a moved, dormant peer woken by a
  task on the peer's original lane. It records task IDs and an earlier
  transfer on that lane. A qualifying reply comes from the same peer,
  wakes the original sender from idle, and is followed by exactly one
  dequeue before that sender wakes the peer again. It measures the time
  between publishing the wake and starting the worker's next busy interval.
  Require at least eight observations and at least 500 µs of summed queue
  delay at the default settings. A recent transfer still holds a lease.
* [Linked](linked.patch) applies on top of Replies. It keeps state per
  physical worker and can place the peer beside its current sender
  even when both have left the starting lane. It excludes helper
  threads, superseded drivers, foreign runtimes and explicit abort
  requests. It skips the attempt if the lane has pending external work,
  needs a helper, has three or more queued jobs at defaults, or its lock
  is busy. Skipped wakes take the original path. Only a successful
  dequeue changes the task's polling owner.

A reply only establishes a dependency on an earlier poll.
In `switch`, the requester awaits half the replies and blocks on the
rest. Each candidate had to rescue a peer once in every run after the
change. A single owner with no spare cannot recover a synchronously
blocked poll. The tests exercise the same risks with a pre-park callback
on the [earlier](results/replies.txt) and [later](results/linked.txt)
versions. That callback runs outside a task and never meets the new test.
The `switch` control verifies a real reunion followed by another rescue.

In the second series with eight pairs and one forced split, the final
completion median fell from 3,084 ms to 102 ms with Linked. CPU fell
from 2,590 to 431 ns per reply and voluntary switches from 410,517 to
372. The deliberately split pair had a median of 16 remote replies
out of 200,000. With no forced split the medians were 104 ms and 103 ms.
In `mixed` the synchronous sender yielding once between requests took
43 ms on the original and 50 ms with Linked, despite zero returns on
both. [Medians](results/return-medians.csv) · [Records](results/return.csv)

The column `home` in those two files counts placements for Parks and
Replies. For Linked it counts actual dequeues caused by the new rule,
also included in `moves` as a subset of queue-delay moves. A subsequent
rescue can supersede a direct placement. The 324 processes in the two
controlled series include 37 and 5 windows with guest steal ticks.
The clock covers the replies through joining all tasks, excluding the
initial forced split. CPU and switch values repeat once per pair in
the raw files. Count them only once per process.

## The unchanged application

The original `lanes` application at [50f229db](../../compat/tokio/README.md)
starts eight pairs without an artificial stall. The first
[three-way comparison](results/handover.csv) and
[20 pairs per width](results/lanes.csv) still showed occasional
multi-second launches for Replies. At 12 workers two of 20 Replies
runs exceeded half a second. Both had more than 340,000 voluntary
switches and work on several late workers. This suggested testing
whether both parties could have moved. The unmodified application
does not record the identity of every endpoint on every exchange.

The next series compared only the original and Linked. Each number in
the first two columns of results below counts launches with at least one
pair finishing after 500 ms. The percentage columns are medians of the
20 within-block differences in cost. Lower costs are better.

| Workers | Original | Linked | CPU/reply | Wall/reply | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 0/20 | 0/20 | −2% | −3% | −1% | −3% |
| 8 | 8/20 | 0/20 | −12% | −7% | −13% | −46% |
| 12 | 8/20 | 0/20 | −13% | −19% | −25% | −73% |

The slowest 8-worker process went from 3,527 to 237 ms. At twelve
workers it went from 3,545 to 140 ms. Using a relative threshold,
at least one pair took twice the within-process median in 17/40
original launches and 1/40 Linked launches at these two widths.
That test catches several pairs finishing late together. These counts
use thresholds chosen after the earlier observation.
Individual losses remained. At eight workers only 11 of 20 pairs
improved p99.9. [Process medians](results/linked.csv) ·
[Paired ranges](results/linked-pairs.csv)

We retained seven other probes at 1, 4 and 12 workers, six pairs each.
[Replies](results/reciprocal-pairs.csv) regressed CPU in all six
12-worker self-wake runs, by a paired median of 48%. In the
[Linked series](results/steady-pairs.csv) the median was −1% with
a range of −14% to +47%. Tiny at one worker used 6% more CPU and
time at the paired median. The series were collected separately.
Code layout, worker activity and host variation can affect these
comparisons. The probes alone cannot attribute a change to a specific
instruction. Retain the pressure, cancellation and switch controls
before selecting a default.

## Reproduction

The five upstream series contain 834 fresh processes. All 34 windows
with guest steal ticks are included. Each executable uses the same
source and full work counts. Only the Unslow implementation varies.
Each two-arm test balances both orders and the three-arm test uses all
six. [Executable identities](results/exchanges.sha256) distinguish the
controlled programs from the original scheduler probes.

Replay from the repository root with Python 3.11 or later.

```sh
d=experiments/peers
python3 -B -m unittest discover -s "$d"
for suite in timer return; do
    python3 -B "$d/exchanges.py" "$suite" "$d/results/$suite.csv" | diff -u "$d/results/$suite-medians.csv" -
done
for suite in handover lanes reciprocal linked steady; do
    python3 -B "$d/peer_cases.py" "$suite" "$d/results/$suite.jsonl.gz" --paired | diff -u "$d/results/$suite-pairs.csv" -
done
```

For a new Linux run use a fresh target directory. The last build argument
points to a [staged source tree](../../compat/tokio/README.md#how-to-replay).
Omit it for just the forced controls. Each build directory is independent.
The two controls expect all four versions to be present in the same
binary directory.

```sh
d=experiments/peers
t=target/peers2
bash "$d/build.sh" "$t" --build --exchanges target/parity/source
for suite in timer return; do
    python3 -B "$d/exchanges.py" "$suite" "$t/$suite.csv" --bin "$t/bin"
done
for suite in handover lanes reciprocal linked steady; do
    python3 -B "$d/peer_cases.py" "$suite" "$t/$suite.jsonl" --bin "$t/bin" --source target/parity/source
done
```
