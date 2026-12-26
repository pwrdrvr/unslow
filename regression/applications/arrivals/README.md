# How much does headroom protect a request?

Four streams receive work at fixed times. Each stream has its own
receiver and spawns one handler per arrival. Every 64 waves, one marked
handler stalls for 5 ms. The stream with the stall rotates. Compare the
eight subsequent requests on that stream with the other 24 arriving at
the same times. The set of followers is fixed before the run. A fast
runtime cannot change which requests count.

## One change at a time

| Path | Receiver | Marked handler |
| --- | --- | --- |
| `clean` | Keeps accepting | Normal work |
| `serial` | Awaits each handler | Normal work |
| `ordered` | Awaits each handler | Sleeps during poll |
| `independent` | Keeps accepting | Sleeps during poll |
| `isolated` | Keeps accepting | Awaits a sleep on the blocking pool |

The sleeps inside a poll are deliberate faults. In `ordered` even a free
worker cannot handle the next request until the receiver submits it.
In `independent` a spare can help if the stalled poll holds the only
worker able to drive that receiver. In `isolated`, there is no need to
detect a stalled owner. The blocking thread counts toward process CPU.

The [handler and receiver](../../examples/arrivals/flow.rs) compile twice,
changing only the scheduler import. Compare stock Tokio and Unslow with
four workers each, then with 16 workers each. Tokio can run all 16.
Unslow has four ordinary owners in both cases, with 12 parked reserves
in the larger configuration. The 16-worker Tokio run is an excess
capacity control. All process threads can use any CPU allowed by the OS.
Report each machine and CPU affinity separately.

## Offered load

A separate process measures nine 64-call windows of the serial arithmetic
after a warmup. Every handler executes the same 128,000 integer iterations.
For target load L, the period is the median serial time per job divided
by L. At L = 25% that gives four serial job times between waves.
At 80% the period is 1.25 serial job times. The four jobs per wave
therefore offer about one or 3.2 CPUs of arithmetic work. Both spacings
are set once for the whole run. This is an offered-work estimate. CPU
frequency, scheduling, other cores and runtime overhead can all change
realized utilization. The Unslow builder's `busy_target` controls the
number of ordinary owners independently of this release rate.

The producer releases all four requests against one clock. When it runs
late, the next due time stays fixed. It submits every overdue arrival.
The first stream submitted rotates. The producer, channel, allocations,
task submissions, work, joins and receiver shutdown are in the measured
process window. Pool construction, starting the four receivers, checking
the result of every request against the periodic reference, sorting,
and pool destruction are outside it. A request ends when its computation
returns, even if the caller collects its result later.

## Run and replay

From `regression/applications/arrivals` in a checkout with the lockfile,
run on a quiet machine. Use fresh output paths.

```sh
mkdir -p ../../runs
python3 -B -m unittest
cargo test --locked --example arrivals
python3 -B experiment.py --build --smoke ../../runs/arrivals-smoke.jsonl > ../../runs/arrivals-smoke.csv
python3 -B experiment.py ../../runs/arrivals.jsonl > ../../runs/arrivals.csv
python3 -B experiment.py --report ../../runs/arrivals.jsonl > ../../runs/replay.csv
cmp ../../runs/arrivals.csv ../../runs/replay.csv
```

Smoke has 40 processes with 64 waves each. Full runs have eight blocks
of 40 fresh processes. Each process has 512 waves, 2,048 results, eight
marked requests, 64 followers and 192 peers. A shuffled block is followed
by its reverse so every pair has balanced order. A Python implementation
recomputes the arithmetic and the ID-dependent digest. The reader checks
the complete order, fixed work, counts, timing bounds and completion order.

## Read the CSV

The 82 comparisons change the runtime, provisioning or application path
at the same offered rate. Costs are in ns per request, switches are per
request, and total cores is process CPU time divided by elapsed time.
`elapsed_over_schedule` divides elapsed time by 512 periods in a full run.
A value close to one is expected for a system keeping up with arrivals.
Throughput is capped by the producer.

- `p50` and `p99` time ordinary requests from the **original due time**
  through completion. The marked requests are excluded even in controls.
  `over_ms_pct` is the percentage of ordinary requests taking at least 1 ms.
- `release99` measures producer lateness, `receiver99` measures time from
  send to the receiver creating the task, and `dispatch99` measures time
  from that point to handler start. Percentiles cannot be added.
- `follower50` and `peer99` time the two fixed groups. Across blocks,
  `due_before`, `sent_before` and `overtook` count followers scheduled,
  submitted and finished before the marked request finished. Always read
  them alongside `followers`. A follower can be due after the hold ends.
- Absolute costs are medians of process summaries. Deltas use paired
  percentage changes with order checks and conservative median intervals
  from the [common reporter](../../report.py). The follower sample is
  deliberately too small for per-process p99 claims. This is a screen.
