# Putting a displaced peer back on the sender's queue

A stall rescue can separate two tasks that each need a reply from the other.
Keeping them apart costs a thread wake on almost every exchange. On an
eight-vCPU Linux guest, the original eight-pair application had a pair
finish after 500 ms in **15 of 60** baseline launches. With measured
recovery that count was **0 of 60**. Two launches still had a pair take
more than twice the median time of its peers.

This is why [bf21eb7](https://github.com/pwrdrvr/unslow/tree/bf21eb79e9729d6decc4035cd8683afb93454c68)
enables recovery. There are costs, including a workload where switching to
synchronous replies required another rescue in every trial.
Use `Builder::peer_recovery(false)` to turn it off. These experiments
isolate the [strict rule](strict.patch) before combining it with external
submission changes.

## What earns a move

The [prior experiment](REPLIES.md) showed that counting wakes or even
parks can misclassify a task that sleeps between synchronous requests.
Here the peer must already have moved away from its original queue.
A worker sending a wake checks its own otherwise empty queue with
`try_lock`. This is the only candidate. Its active driver must be the
current worker. Helpers, unrelated runtime contexts and foreign threads
cannot claim a matching numbered slot.

The sender must have finished a busy interval. Only a reply issued in
the peer's task context, followed by the first dequeue of that interval
and a wake back to the same peer, earns a sample. A sample measures
time from that reply entering the queue until the worker begins dispatch.
Arming a wait does not prove the OS put the thread to sleep. A poll
that blocks on a synchronous response never completes this cycle.
The rule requires eight samples, at least 500 µs cumulative wait and
an expired transfer lease at default settings. A different pair, lane
or transfer starts a new sample. A failed attempt forwards the wake to
the previous owner. Nothing waits for another message before publishing.

The new placement changes the owner at poll claim. The old registry
continues to hold suspended tasks. `peer_moves` is a subset of
`delay_moves`, counted on a changed dequeue. The decision leaves the
stall recovery timer alone.

## Unchanged scheduler application

The application from [50f229db](../../compat/tokio/README.md) runs
eight independent pairs with 200,000 replies each. Rust 1.97.1,
Linux x86-64, AMD, eight virtual CPUs. Twelve workers oversubscribe
this guest. Twenty blocks per width balance both launch orders.
All 120 processes are included. The thresholds were chosen after
earlier observations. The last two columns compare changes within
matched blocks, then take the median.

| Workers | Last pair over 500 ms, base → strict | Worst last pair, ms | CPU | Elapsed |
| ---: | ---: | ---: | ---: | ---: |
| 4 | 2 → 0 | 2,772 → 284 | −1.8% | +3.9% |
| 8 | 7 → 0 | 3,057 → 259 | −5.3% | −4.4% |
| 12 | 6 → 0 | 3,227 → 138 | −4.3% | −7.2% |

At eight workers, summing the same 20 fixed-work runs shows a larger
effect. Total process CPU fell 54.6%, system time 95.8%, voluntary
switches 99.6% and elapsed time 84.3%. A few long runs account for
much of that difference. In 8 of the 20 blocks elapsed time still
went up. The paired median p99.9 fell 31.3%, with six increases.
A small gap between the two last finishers can hide several slow pairs.
Requester thread changes can also miss an entire conversation between
two tasks that each stay on their own worker.

[Full application records](results/recovery/lanes.jsonl.gz) ·
[Seven other applications at 1, 4 and 12 workers](results/recovery/controls.jsonl.gz)

## Expected failures and negative controls

[The instrumented conversation](peers.rs) with [additional modes](exchanges.patch)
records both endpoints, checksum and completion of every pair. The split
mode blocks one requester during setup until its responder runs elsewhere.
Setup finishes before the timed messages. Each cell has six permutations
of original, the previous Linked proposal and strict. The 162 processes
are in [forced.csv](results/recovery/forced.csv). Usage repeats on each
lane row, so count it once per process.

* With eight pairs and the last pair split, the median process took
  3,179 ms originally, 113 ms with Linked and 114 ms with strict.
  Original to strict CPU per reply went from 3,481 to 461 ns. The
  displaced pair's median count of remote replies fell from 200,000 to 13.
  Eight initially local pairs can also split during a run. Three of six
  strict launches in that control recorded recovery.
* With a single split pair, the 32,768 asynchronous messages took
  420 ms originally and 15 ms with strict. All six strict launches
  recorded one recovery and no further stall rescue.
* Synchronous replies, synchronous replies plus a yield, synchronous
  replies plus a timer, and asynchronous replies paced by a timer all
  recorded **zero** recoveries and zero subsequent stall rescues with
  strict. Sleeping or yielding alone was insufficient.
* Switching from async to synchronous replies halfway through a single
  conversation led to one recovery followed by one required stall rescue
  in **all six** strict launches. No non-preemptive scheduler can rule
  out the next poll blocking. If that behavior is known, use a blocking
  pool or keep the peers apart.

## Costs outside the target

In 252 additional launches the one-worker tiny probe cost 8.1% more CPU
in the median pair and lost all six comparisons. We reran selected controls
with single-worker runs pinned to one CPU. The same two probe hashes
then gave −6.8% in the median pair and nine wins out of twelve.
Four-worker cancellation and self-wake CPU costs rose 10.4% and 10.8%
in the first series, then 1.1% and 1.2% in the repeat. Treat these as
sensitive to placement and run conditions.

The [separate state variant](compact.patch) boxes the exchange record and
moves code out of line. In the [linked binary](results/recovery/c31-strict-asm.csv),
`Lane::enqueue` had 386 static instructions, up from [98](results/recovery/c31-base-asm.csv).
The [smaller caller](results/recovery/c31-compact-asm.csv) had 115 plus
310 in `Lane::rejoin`. These counts include slow and cleanup paths.
The separate allocation brought no consistent advantage. In the
[360-launch repeat](results/recovery/layout.jsonl.gz), the eight- and
twelve-worker lane controls went from 7 of 24 over 500 ms to zero on
both candidates. We kept the inline state.

We also ran two AB/BA comparisons of all seven root workloads, two pool
sizes and three CPU budgets. Each has 504 fresh processes. The
[first](results/recovery/pair28.csv) used the old compare CLI versus
a version adding caller modes, with the same work loop. Four-owner
skew at 1× cost 10.3% more CPU in the median pair. The
[second](results/recovery/pair31.csv) held that CLI fixed on both sides.
Four-owner compute at 4× used 9.3% more CPU, delivered 7.9% fewer jobs/s
and raised p99 by 7.6%, losing all six pairs on all three metrics.
Eight-owner fanout at 1× used 6.1% less CPU but rate fell 1.2%.
One-owner injection at 4× used 10.5% less CPU and improved rate 11.6%.
The six-for-six CPU losses occurred in different settings across the two
series. These controls rule out a blanket speedup claim.

## Replay

Run from the repository root. The record checks use the Python standard
library. They verify complete plans including arm order, operations and
per-lane checksums where available.

```sh
p=experiments/peers
r=$p/results/recovery
for s in lanes controls; do
    python3 -B "$p/recovery.py" "$s" "$r/$s.jsonl.gz"
    python3 -B "$p/recovery.py" "$s" "$r/$s.jsonl.gz" --paired
done
python3 -B "$p/recovery.py" forced "$r/forced.csv"
python3 -B "$p/layout.py" "$r/layout.jsonl.gz"
for n in 28 31; do python3 -B "$p/recovery.py" root "$r/pair$n.csv"; done
```

To collect fresh data on Linux, use an empty output path and a source
tree staged from the [pinned inventory](../../compat/tokio/README.md).
Omit the last argument to skip building the unchanged upstream clients.
The probes require those clients. The latest compiler and host need
not reproduce the recorded [hashes](results/recovery/sha28.txt) or
[layout build](results/recovery/c31-sha.txt).

```sh
p=experiments/peers
o=target/replies
bash experiments/replay.sh peers "$o" build "$TOKIO_SOURCE"
for s in lanes controls; do
    python3 -B "$p/recovery.py" "$s" "$o/$s.jsonl" --bin "$o/bin" --source "$TOKIO_SOURCE"
done
python3 -B "$p/recovery.py" forced "$o/forced.csv" --bin "$o/bin"
python3 -B "$p/layout.py" "$o/layout.jsonl" --bin "$o/bin" --source "$TOKIO_SOURCE"
for b in base base-cli; do
    python3 -B scripts/pair.py "$o/bin/$b-compare" "$o/bin/strict-compare" \
        --repeat 6 --cpus 1 4 8 --profiles chain compute fanout yield inject echo skew >"$o/$b.csv"
done
```
