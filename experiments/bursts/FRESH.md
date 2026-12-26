# Preserving a fresh request when the coordinator drains the inbox

[All comparisons](arrival.md) · [six-order grid](arrival.csv) ·
[300 extra triples](arrival-tails.csv) · [binary hashes](arrival.json) ·
[guest and compiler](arrival-host.txt) · [clean export checks](arrival-tests.txt) ·
[scheduler rules](../../docs/runtime.md)

We saw occasional 1.7 ms waits during the [incremental study](INCREMENTAL.md).
A CPU budget of eight had room for more than two active workers, but
occasionally only the parent and one helper worked through the first
batch of 128 costly children. That batch alone contains 3.125% of the
4,096 jobs, enough to move p99.

## Which request owns the cooldown?

An owner helped finish the warmup. Its lease was still active when a
new external parent arrived. A lone root can share its own newly spawned
children during this lease. The old scheduler recognized the root when
the worker drained its inbox. Sometimes the coordinator had already
drained the same inbox under the same queue lock. The worker then
treated that parent like part of the previous request. It processed
children locally until the cooldown expired, then the coordinator
could send half the remaining queue to one helper.

The [deterministic test](../../src/scheduler/burst/tests.rs) forces
both orders with the same clock. It failed on `98ea057` specifically
on the coordinator path. In `e4a7b40` the item itself carries the
eligibility bit. The worker only grants it to an isolated first poll
on its original placement. The test also covers a previously queued
task, two arrivals in one batch, a reawakened task, and a root that
moved after the coordinator drained it. A separate test puts a hot
wake ahead of an already queued root.

One other failure path was visible in a diagnostic run. The idle
list lock was briefly busy during the first costly sample. The owner
can now try again once after two more useful turns. A successful
invitation, including a partial distribution, stops retries. A second
forced schedule holds the lock across the first attempt and, separately,
across both attempts.

## How often did the long wait occur?

We compared the same release binaries for the grid and for an additional
300 triples at eight workers. Each process warms its own pool. Every
triple runs exactly 4,096 jobs per binary, with a single client, 128
children per window and 18,000 arithmetic rounds per child. The threshold
is applied to **each process's p99**, measured from submission until
ordered collection. One count means one process exceeded that threshold.

| Scheduler | CPU ns/job | Thousands of jobs/s | Median p99 µs | Processes with p99 > 1 ms |
| --- | ---: | ---: | ---: | ---: |
| Unslow `98ea057` | 20,428 | 326.6 | 466.6 | 39 / 300 |
| Unslow `e4a7b40` | 20,398 | 328.6 | 457.2 | 17 / 300 |
| Tokio 1.55.0 | 20,235 | 333.2 | 394.1 | 49 / 300 |

Tokio retained the lowest median CPU and p99, and the highest throughput.
The change reduced the frequency of long waits in this sample. Some
delays remained. Before the change, 18 of the 39 slow processes had more
moves than twice the batch count, consistent with larger transfers.
After the change it was five of 17. This aggregate can miss a large
transfer if another batch moved only one task. The timing runs do not
record individual queue decisions.

The conclusion depends on the threshold. At 450 µs the exceedance counts
were 193 / 175 / 95, and at 1.5 ms they were 29 / 8 / 29. The later build
had lower p99 than the prior one in 156 of 300 triples and lower than
stock in 117. The [sensitivity table](arrival.md#sensitivity-to-the-cutoff)
shows where the direction changes. At 1 ms there were 34 triples with
a long wait only in the prior Unslow run, 12 only in the later one,
five in both and 249 in neither.

The timing and diagnostic runs were separate. The timing binaries have
no diagnostic logging. The extra triples used all six arm orders 50 times
in sequence. Host steal was 220 of 68,728 ticks (0.32%) summed over
whole subprocesses on all vCPUs. Some individual slow processes reported
zero steal ticks, including 21 before, five after and 23 for Tokio.
A zero count cannot rule out shorter delays or descheduling inside the VM.

## Other workloads

The [full grid](arrival.md) uses 1,476 more processes. It covers the
standard seven cases at 1, 4 and 8 and ten additional stress cases at
4 and 8 for each physical pool. U1 has one worker per unit, U4 has four
with the same normal polling budget. Each has its own stock control at
one worker per budget unit. The unpinned guest had eight vCPUs and
116 steal ticks out of 108,305 (0.11%). No samples were removed.

| Nested chain | Budget | CPU ns/job | Million jobs/s | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| U1 / Tokio | 1 | 408 / 409 | 2.45 / 2.44 | 27.7 / 28.4 |
| U1 / Tokio | 4 | 507 / 1,711 | 7.44 / 2.38 | 11.2 / 28.1 |
| U1 / Tokio | 8 | 500 / 2,642 | 11.51 / 2.97 | 4.8 / 23.1 |
| U4 / Tokio | 1 | 436 / 418 | 2.39 / 2.39 | 29.2 / 31.5 |
| U4 / Tokio | 4 | 494 / 1,859 | 7.48 / 2.15 | 11.0 / 30.2 |
| U4 / Tokio | 8 | 474 / 2,445 | 12.88 / 3.23 | 4.2 / 22.2 |

- At four and eight, both configurations improved CPU and throughput
  against their stock control in all six chain pairs. At one, U1
  improved both in four pairs and U4 in none.
- For the 21 standard settings U1 had lower median CPU and higher
  median throughput than stock in 19, and U4 in 16. Including the
  stress cases, U1 had both in 25 of 41 and U4 in 22 of 41.
  The tail-sensitive screen in the report identified 14 U1 and 15 U4
  wins versus Tokio, and 18 losses for each.
- The changes themselves produced a mix of results. Relative to the
  preceding Unslow build, U1 at four used 10% more CPU on the chain.
  For 768 medium children, U1 at four took 544 µs at p99 versus 358 µs
  on the previous build and 316 µs on Tokio. At eight, U1 costly 513
  still trailed stock by 9% in rate and 46% at p99.
- U1 echo at budget one used 45,804 ns/job against Tokio's 5,260. The
  worker and the dedicated driver can run on separate vCPUs in this
  measurement. At eight, U1 echo improved CPU and throughput over
  stock but had 210 µs p99 against 195 µs.

## Follow-up with CPU affinity

We followed the 10% four-owner chain CPU regression with a separate
[18-pair comparison](arrival-pinned.md) using the two Unslow binaries.
The original gap did not reproduce with affinity. Four-owner U1 cost
525.6 → 522.4 CPU ns/job and delivered 7.00 → 6.79 million jobs/s.
There were other losses. With four CPUs, U4 yield CPU rose from
112.4 to 127.6 ns/job. At eight, U1 injection p99.9 increased from
91 to 121 µs. Total steal across the control series was 347 of
42,362 ticks (0.82%). Compare within each run. The three masks constrain
all threads of each process to [one](arrival-pinned-1.csv),
[four](arrival-pinned-4.csv) or [eight](arrival-pinned-8.csv) Linux vCPUs.

## Accounting checks

In the linked x86-64 binary, `Core::after_poll` grew from 216 to 234
instructions. `Queue::push` shrank from 123 to 104. None of the selected
bodies gained explicit locked instructions or memory exchanges.
[Before](arrival-before-native.csv) and [after](arrival-after-native.csv)
show static counts including alternate paths.

Separate whole-process `strace` replays of the later U1 binary counted
105 futex calls on chains and 50,163 on external injection. Stock
counted 553 and 14,797. Scheduling can change substantially under a
tracer. Use [before and stock](arrival-before-calls.csv) and
[after](arrival-after-calls.csv) to locate work for investigation.
They cannot quantify how many calls happened in the timed interval.

## Reproduction

From a full clone, run the following on Linux. Use a fresh stem for a
new build. To
split across command time limits, use `--out target/new.csv --trial N`
for N from 1 through 6 in order, then `--repeat target/new.csv` for
the 300 triples, as in this run. The second stage verifies the recorded
executables before using them. See [machine code](README.md) for the
linked disassembly command.

```sh
python3 -B experiments/bursts/arrival.py --out target/new.csv > new.md
python3 -B experiments/bursts/arrival.py --trace target/new.csv
for n in 1 4 8; do
  taskset -c "0-$((n-1))" python3 -B scripts/pair.py \
    target/bursts/new/before/target/release/examples/compare \
    target/bursts/new/after/target/release/examples/compare \
    --cpus "$n" --repeat 18 --profiles chain fanout yield inject \
    >"target/new-pinned-$n.csv"
done
python3 -B experiments/bursts/arrival.py --pinned target/new.csv
python3 -B experiments/bursts/arrival.py --summary experiments/bursts/arrival.csv \
  | diff - experiments/bursts/arrival.md
python3 -B -W error -m unittest discover -s experiments/bursts
```

To force the queue schedules separately in the current source tree,
run `cargo test --locked --all-features --lib burst::tests`. The
deterministic tests drive real queues, using explicit observation times
and controlled locks, so they do not rely on an OS scheduling accident.
