# Can a few slow children predict the rest of a queue?

**Keep the current policy.** Three slow children were a useful signal for
one repeated calculation and an expensive mistake for another. On eight
owners the same rule reduced elapsed time by 68% on alternating work
but raised CPU by 16% and p99.9 by 62% when just the first three children
to run were expensive. Both outcomes survived every single-block omission.

For callers that know the cost, the [task size comparison](../README.md)
gives a simpler option. Group small independent calculations only when
enough groups remain to occupy the available CPUs. A 128-item wave split
into groups of eight leaves 16 tasks, below the default threshold of 32.
Use smaller groups for expensive calculations. Keep independent deadlines
and cancellation boundaries separate.

## What changed

Each [experimental patch](variants/) applies alone to
[af56442](https://github.com/pwrdrvr/unslow/tree/af564420bda4599733a58326b24287c29e12b94d).
No change to the installed runtime follows from this study. All candidates
used parked workers, advertised idle destinations, visible owner queues,
bounded work transfers and the existing stall rescue. The baseline already
moves work after a delay, under pressure or on a stall.

The first ten candidates recognized a producer filling an empty queue
in one poll with 8 to 31 tasks at the default settings. They offered
consecutive pairs to named helpers under different conditions. A slow
sample needed at least 16 µs. A projection multiplied a measured duration
by the number of corresponding units in a wave and compared it to 500 µs.
Samples use elapsed time, so OS descheduling can qualify. Recent history
expires after 16 ms.

| Series | Candidate | Decision |
| --- | --- | --- |
| estimate | waited | At the intended penultimate turn, record a delay only if one original task remains. Apply it to a later matching width. |
| estimate | forecast | Project the duration of the first two turns, with reuse on the next matching width. |
| pairs | aged | Require two slow pairs and at least 500 µs actually elapsed across them. |
| pairs | twice | Require the projected delay on both pairs. A previous qualifying wave allows an offer after the first pair. |
| turns | sampled | Require two of the first three turns to be slow enough individually. |
| turns | recent | Also let a previous matching width qualify the next wave early. |
| siblings | siblings | Count the first turn and subsequent removals from the original FIFO prefix. Ignore intervening hot wakes. |
| siblings | producer | Also use recent evidence from the same issuing task and width. |
| delay | observed | Let the coordinator notice actual elapsed delay. Give that producer one chance to apply the observation early on the next matching wave. |
| delay | sustain | Require three qualifying siblings out of five. Reserve samples for the next decision even when sharing early. |
| oldest | slices | Divide the normal half-queue transfer among idle helpers when that much original FIFO work is confirmed old. |
| oldest | spread | Divide the confirmed old prefix among the source and up to seven idle destinations. |

The last two policies operate only in the coordinator on an uncontested
delay request with fewer than 32 entries. Each extra helper needs at
least two tasks. They reuse the existing age observations, recheck the
idle lanes with `try_lock` and leave the ordinary worker path alone.
A new poll does not issue a speculative transfer based on an old wave.

## Where the estimates fail

The caller submits in order and collects joins in order. The last child
can run first from the hot slot. A producer waiting for the first join
can wake as soon as the first FIFO child finishes. In a separate
[order trace](order.csv), all 282 complete waves at width 129 began
with the following three polls on the issuing thread after submission.

1. The tail child ran just item 128.
2. The first FIFO child ran items 0 through 7.
3. The producer resumed to collect results.

At width 128 the tail had eight items. Projecting from the first three
turns at width 129 therefore measured a short child, one full child and
a continuation. Counting original siblings recovered much of the missed
parallelism. It did not establish that remaining siblings had similar cost.

| Alternating items, eight owners | Width | CPU/item | Elapsed | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: |
| sampled | 128 | +3.2% | −64.4% | −54.6% | −56.4% |
| sampled | 129 | +1.4% | +0.5% | +0.8% | +2.3% |
| producer | 129 | +3.2% | −70.8% | −42.7% | −59.8% |
| observed, repeat | 128 | +4.0% | −44.9% | −11.2% | −12.4% |
| sustain, repeat | 128 | +3.2% | −68.0% | −49.6% | −48.8% |
| sustain, repeat | 129 | +4.3% | −67.5% | −46.1% | −40.8% |
| spread | 128 | +0.7% | +0.3% | +0.3% | −2.1% |

For the second set of controls, each child computes one item. The caller
always submits slots 0 through 15 in that order. Only the amount of work
per ID changes. The first-three control makes slots 15, 0 and 1 expensive.
The first-two control makes 15 and 0 expensive. Each expensive item uses
144,000 rounds, each tiny one uses 16. The names describe the expected
local start order, which can change after a transfer. The input and the
oracle never reorder jobs to manufacture that order.

| Eight owners | Series | CPU/item | Elapsed | p99 | p99.9 |
| --- | --- | ---: | ---: | ---: | ---: |
| forecast, only slot 15 expensive | position | +48.3% | +20.4% | +67.9% | +250.7% |
| forecast, only slot 0 expensive | position | +47.7% | +24.3% | +93.9% | +404.8% |
| producer, first two expensive | position | +21.3% | −7.1% | +78.5% | +393.3% |
| producer, first two expensive | duration | +17.0% | −11.4% | +11.1% | +121.0% |
| sustain, first two expensive | duration | −0.2% | +0.4% | +0.9% | +6.2% |
| sustain, first three expensive | repeat | +16.1% | −8.4% | +19.2% | +61.9% |
| observed, first three expensive | repeat | +5.4% | −0.2% | +15.5% | +22.3% |
| unchanged binary again, first three | repeat | +0.6% | +0.6% | +1.2% | +3.2% |

When just those first three were expensive, `sustain` had a median of 1,501 displaced dequeues and
1,388.5 process switches. The original had zero and 220.5. Removing any one
of the 12 blocks left a CPU increase of 15.2% to 17.1%. With 128 tiny
items grouped by eight, an initial 8.7% CPU increase for `sustain` fell
to 0.8% on repeat. Small changes need more evidence.

The controls also include expensive work late in the queue, a change
of cost between waves, and mixtures of the two. In `duration`, when all
16 children were expensive, median elapsed time was 119.4 ms for the
original, 47.2 ms for `sustain`, 28.1 ms for `producer` and 25.9 ms for
stock Tokio 1.55.0. With only the first two expensive it was 89.3, 89.9,
79.4 and 48.0 ms respectively. These medians are per executable. The
tables report the median of within-block changes from the original.

## What remains useful

Actual age can identify some genuinely parallel work. At 128 uniformly
expensive items grouped by eight, `spread` reduced elapsed time on all six
eight-owner pairs. The paired medians were −28.1% elapsed, −1.8% CPU,
−14.6% p99 and −16.9% p99.9. The median number of transfer batches
grew from 32 to 132 and switches from 232 to 276. Dividing just the usual
half among more helpers (`slices`) improved elapsed time only 2.2%.
The source still had half the work.

Waiting for age gave little help at the original 128-item alternating
boundary. At 248 alternating items `spread` saved 20.2% elapsed but added
4.0% CPU. With the first four expensive tasks at width 16 it added
13.0% to p99.9. The control covers a single active producer. Additional
locked queues, simultaneous admission and the availability of helpers
for unrelated stalled tasks need separate checks before deployment.

## Audit and reproduction

[Summary](summary.csv) · [raw inputs](data/) · [policy patches](variants/)
· [native instruction counts](native/) · [order witness](order.csv)

The nine series contain 11,472 timed processes on an eight-vCPU Linux
x86-64 guest with Rust 1.97.1. Each launch ran on the first four or eight
vCPUs. The tables above use one worker per owner. The grouped tests also
include four workers per owner at the same CPU budget. The stock arm is
present in `position` and `duration`. All release integration, library
and doc tests ran for each candidate, along with strict all-feature Clippy.
The [host description](../../bursts/order/host.txt) records the guest
configuration. These are shared virtual CPUs. Guest steal accounted for
6,112 of 1,264,282 ticks measured across process envelopes. No row was
removed. Do not project these results onto Arm or isolated hardware.

The three-arm experiments use all six orders. The five-arm experiments
use ten blocks with each order and its reverse. The four-arm repeat uses
12 blocks, balancing each position and including a second invocation of
the baseline executable as `twin`. Every plan shuffles the settings inside
each block. Percent changes compare corresponding launches. The summary
includes omission ranges, counts with lower cost, raw medians, user and
system time, actual moves and switches. Tail percentiles measure submission
through ordered result observation, including waiting for earlier results.
The same application verifies the result of every index outside timing.
The replay checks a fixed checksum, work and spawn counts, executable
selection, clocks, move accounting, host ticks and all planned positions.

The [separate trace](order.py) instruments the issuer and each child with
a mutex-protected event record. It validates 2,013 waves and 51,238 events
across 42 processes. Its times do not enter any comparison. A child could
already be running remotely when the issuer recorded the end of submission.

The static counts cover the linked `compare` executable for each policy,
including the scheduler but excluding the custom example logic. For example,
`Core::after_poll` grew from 234 instructions in the original to 443 for
`sustain`. The two coordinator-only builds produced the same selected
counts as the baseline. The parser does not cover the entire inlined
coordinator. Static sites cannot determine how often a path ran.

From the repository root with Python 3.10 or later the following commands
replay the archives and stage the source trees under a fresh `target` path.

```sh
d=experiments/grain/short
python3 -B "$d/review.py" --check
python3 -B "$d/order.py" --check
python3 -B -m unittest discover -s "$d"
bash "$d/build.sh" all stage
```

On Linux use `bash "$d/build.sh" repeat run` for the balanced repeat or
replace `repeat` with a series name from [review.py](review.py). Use
`order` for the instrumented runs. For all runs together choose `all run`
with a fresh output directory. Estimates are kept per series even when
two runs used the same binary. Every staged build checks the frozen
source and modified file digests, plus [eight generated Rust
inputs](data/inputs.sha256). We recorded executable hashes for four series. The
[position file](data/position.txt) lists base, forecast, siblings and
producer in order. The [duration file](data/duration.txt) lists base,
producer, observed and sustain. The [repeat file](data/repeat.txt) lists
base, observed and sustain. Each oldest build has its own hash file in
[data](data/). The stock selector runs from the base binary.
