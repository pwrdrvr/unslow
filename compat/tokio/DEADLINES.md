# Two ways to avoid unnecessary timer work

Two local changes in the application reduced timed CPU in all 96
same-runtime pairs. Both changes helped on **both** executors. The
examples here narrow what the program asks the timer to do. The
unchanged clients and their results remain separate.

## When a ready message already exists

The original watchdog fills a channel with 64 numbered messages. For
each message it sets a 30-second timeout, polls the timer first and
verifies the next ID. Most timers are created and immediately cancelled.

[`receive_before`](narrow.rs) first checks the deadline. If it has
expired, the message stays queued. Otherwise try a single cooperative
`poll_recv`. Only a pending result needs a timer. The slow path races
the original absolute deadline with the receiver, checking the timer
first. There is no busy loop. This keeps the driver available and makes
the common path cheaper, including on stock Tokio.

Use this for a single receiver with deadline priority at the instant of
checking. An already available message can finish after the clock crosses
the deadline between the check and the poll. Neither implementation can
preempt application code or give a hard real-time guarantee. Do not carry
the result over to a workload in which most receives have to wait.

## When only the final deadline is observable

The original `tighten` client resets one sleep 64 times in a synchronous
loop. It checks that the final deadline is 63 ms earlier than the first
and has not fired. No other code observes an intermediate deadline.
[`publish_earliest`](narrow.rs) computes the minimum over the batch
and resets the sleep once. This preserves the final value for a sequence
of decreasing deadlines. It also handles an empty batch or an unordered
collection when the required policy is the minimum. A stream with
observable intermediate updates or a last-writer-wins rule needs another
implementation.

## Measurements

At four workers, medians over eight fresh processes per variant were

| Application | Executor | Original CPU ns/item | Changed CPU ns/item | Original p99 µs/batch | Changed p99 µs/batch |
| --- | --- | ---: | ---: | ---: | ---: |
| Watchdog | Tokio | 232.62 | 193.68 | 25.16 | 21.15 |
| Watchdog | Unslow | 167.59 | 119.95 | 21.46 | 16.08 |
| Tighten | Tokio | 43.80 | 10.78 | 2.975 | 0.425 |
| Tighten | Unslow | 44.79 | 8.70 | 2.980 | 0.400 |

The [complete table](results/deadlines.csv) gives CPU and elapsed time
per item, p99 and p99.9 per 64-item batch, whole-process CPU, system time
and switch counts. Ratios are the medians of paired ratios. `reduced`
counts pairs with strictly lower cost. A ratio is blank if any original
value was zero. All 96 pairs also improved elapsed time per item.
The changed watchdog on stock Tokio lowered p99 in six of eight pairs
at four workers and seven of eight at eight workers. Every other setting
had eight lower p99s. This is a descriptive result from one eight-vCPU
AMD EPYC Linux guest.

We used the fixed 12,000 batches of 64, with 768,000 input items and
12,000 latency samples in each process. In `tighten` that denominator
counts offered deadlines. The number of timer mutations deliberately
changes. The original timestamps, yield schedule and assertions are
unchanged. The four combinations of executor and application occupy each
position twice per setting in eight balanced blocks. All [192 rows](results/edits.jsonl.gz)
are retained. Guest-wide steal was 23 ticks in 15,471 across child windows.
[The digests](results/variants.json) distinguish each executable.

The generated clients add four checks on each engine. They cover an
expired deadline with data ready, actual timeout, delayed data and
closure, cancellation without consumption, an empty deadline batch,
non-monotonic inputs and eventual timer expiry. All passed.

## Reproduction

Start with the [pinned source staging](README.md#how-to-replay).
Use a fresh directory on Linux. On macOS the timing runner requires a
live whole-machine PwrAgent CPU checkout.

```sh
u=compat/tokio
v=target/variants
python3 -B "$u/variants.py" target/parity/source "$v" --cache target/parity/target
python3 -B "$u/compare.py" "$v" "$v" target/edits.jsonl --suite edits --workers 1 4 8 --reps 8
python3 -B "$u/deadlines.py" target/edits.jsonl "$v/variants.json" > target/deadlines.csv
```

[The generator](variants.py) changes only a separate copy and checks the
foreign executor example too. To reproduce the separate alternative
wheel failure on both builds, use `--wheel` with the same prepared tree.
Its exit code is nonzero at this revision.
