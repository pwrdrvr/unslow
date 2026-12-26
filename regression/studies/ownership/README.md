# Where keeping work together pays

**Start with the point where work enters the pool.** In a four-worker Linux
run, one change to the caller brought the CPU cost of a short Rayon request
from 18.02 µs down to 0.36 µs. The Rayon worker count and code inside the
request stayed the same. The caller already had 96,000 requests. It could
enter Rayon once for the series.

The next question was what to do when a stream only has one request ready.
On eight concurrent streams in that Linux guest, keeping each dependent spawn chain on one
worker cut CPU by about 60% under either async runtime. That same policy
made a mix of heavy and light requests take about **3.6 times as long**.
Keep the helpers available when one request can use several CPUs.

[All confirmation tables and intervals](tables.md) ·
[All comparisons, including the screen](comparisons.csv) ·
[Raw data](raw/) · [Protocol and reproduction](#reproduce)

## Three changes worth separating

1. **Amortize entry.** Tokio and Unslow schedule futures, including the work
   that wakes up when a result arrives. [Rayon](https://docs.rs/rayon/latest/rayon/)
   runs CPU jobs, including [joins](https://docs.rs/rayon/latest/rayon/fn.join.html)
   that can borrow from the caller. A synchronous caller can hold the root
   of an available series on a Rayon worker.
2. **Place the CPU request.** An async caller can submit an owned request,
   await the reply, and use ordinary Rayon inside it. Splitting a pool into
   smaller groups changes who can help with that request.
3. **Change the async executor.** Hold the Rayon layout fixed for this test.
   The CPU and elapsed measurements include both sides of the handoff.

The numbers below are medians of **paired changes** against the stated
reference. Lower means cheaper or faster. These examples come from the
12-block AMD EPYC confirmations. Each case has its own denominator.

### 1. Enter once for an available series

The direct [fixture](../../src/parallel.rs) compares this loop

```rust
for job in &ready {
    let result = pool.install(|| job.execute());
    consume(result);
}
```

with the same loop inside an outer [install](https://docs.rs/rayon/latest/rayon/struct.ThreadPool.html#method.install)

```rust
pool.install(|| {
    for job in &ready {
        let result = pool.install(|| job.execute());
        consume(result);
    }
});
```

The inner calls remain to isolate the change. Actual code can call the
existing inner function directly when it already runs on this pool. Use
the pattern when the loop and its state are safe to run on a Rayon worker.
Keep waiting for network arrivals, downstream backpressure and other
blocking work outside this loop.

| Request | Operations per process | CPU | Elapsed | p99 |
| --- | ---: | ---: | ---: | ---: |
| 256 steps of integer arithmetic | 96,000 | −98.0% | −93.1% | −96.7% |
| Search with a hit at the midpoint | 30,000 | −70.6% | −68.8% | −69.1% |
| Map and reduce 2,048 integers | 7,200 | −25.0% | −25.5% | −38.9% |

For the short request, measured switches fell from 1.80 per operation to
below 0.001. Median kernel share fell from 69% to 3%. The experiment
changes where the caller runs and how often it crosses into the pool.
It cannot price an individual steal, wakeup or system call. The short
request itself has no internal parallelism. Also compare against an
ordinary serial loop before paying for a pool in an application.

The whole interval includes the outer entry and return. Per-operation
latencies time the inner call. For the hot iterator, CPU cleared the
screen while p50 remained uncertain. All three cases use stock Rayon.

### 2. Keep eight streams busy

The [bridge](../../src/bridge.rs) has eight closed-loop streams with one
request in flight per stream. Each runs a warm-up and checks results.
Four Rayon workers either share one pool or run as four separate
one-worker pools. Each stream has a stable home by ID, two streams per
home. A home is a worker group. There is no OS CPU affinity. Four async
workers handle the client tasks in either layout.

| Shared → four homes | CPU with Tokio | CPU with Unslow | Elapsed with Tokio | Elapsed with Unslow |
| --- | ---: | ---: | ---: | ---: |
| 2,048 dependent Rayon spawns | −64.4% | −60.0% | −64.4% | −58.6% |
| Hot iterator | −51.1% | −52.2% | −49.8% | −52.9% |
| Midpoint search | +209.9% | +219.0% | +277.9% | +315.4% |
| One heavy stream, seven hot streams | −7.3% | −7.9% | +260.0% | +256.8% |

* Each chain has one available continuation. Independent streams supply
  useful parallelism. Chain p99 dropped 85.7% under Tokio and 83.6% under
  Unslow. The chain consumes a fixed number of spawns and returns a sentinel.
* The iterator has splits, but a worker can finish a small iterator alone.
  Unslow's median latency change was uncertain even though CPU fell.
* The search uses `find_any` at index 65,536 in 131,072 elements. A helper
  can encounter the answer immediately after a split. A lone worker may
  test half the range. Equal answers do not imply equal amounts of work.
* In the mixed case, each stream must finish 64 requests. The heavy
  stream does 131,072 items × 64 arithmetic steps per request. Splitting
  the pool limits it to one worker even after other streams finish.
  Using two pools of two still added 92% elapsed time on both executors.
  Heavy p99 has just 64 observations in each window. Elapsed time covers
  all 512 completions.

The same pattern can be tried with either executor via the
[CpuLanes example](../../README.md#two-ways-to-keep-ownership).
Select `Placement::Shared` for an unknown mix. Test
`Placement::Home { width: 1 }` for independent streams of small CPU work
that can each finish alone. A blocking interdependency can deadlock a
one-worker group. The spare policy in the short screen only reroutes
whole requests at submission.

### 3. Hold CPU placement fixed

With the shared pool, changing Tokio to Unslow for the hot iterator
increased CPU by 19% and p99 by 124%. Holding the four homes fixed,
Unslow used 13.4% more CPU on that case. The executor-only comparisons
produced no across-the-board win on this Linux run. The savings in the
previous section belong to **CPU placement**. Neither changing the async
executor nor grouping small jobs makes a running poll preemptible.

## Which results carried over to the M2 Max?

The four-worker repeat used the same 12 blocks and the same source and
runner hashes. The [two-host tables](tables.md) include every arm. The
strongest portable results came from reusing a ready series and giving
each small, independent iterator a home.

| Change on M2 Max | CPU | Elapsed | p99 |
| --- | ---: | ---: | ---: |
| Outer install, short request | −98.3% | −94.5% | −97.1% |
| Outer install, midpoint search | −85.8% | −86.9% | −86.7% |
| Outer install, hot iterator | −48.5% | −49.5% | −27.7% |
| Four homes, Tokio hot iterator | −60.6% | −65.2% | −89.7% |
| Four homes, Unslow hot iterator | −57.4% | −66.5% | −92.7% |
| Four homes, Tokio midpoint search | +254.5% | +302.2% | +77.9% |
| Four homes, Unslow midpoint search | +175.2% | +200.7% | +62.0% |

The short request dropped from 27.60 to 0.46 µs of CPU. Kernel share
fell from 73.4% to 2.1%. See also the [12-worker repeat of ten earlier
cases](../kernel/README.md). Changing only the async executor under the
shared hot iterator increased CPU by 36.6% and p99 by 127.8% here.

The mixed request failure repeated. Four homes took 3.81× as long under
Tokio and 3.76× under Unslow. Light request p99 improved at the same
time. Measuring only the typical stream would have hidden the long finish.

**The Linux spawn-chain win did not carry over reliably.** With four
homes the M2 paired CPU change was −19.8% [−31.3%, +19.1%] under Tokio
and −12.8% [−21.1%, +9.2%] under Unslow. The p99 estimates rose 53.0%
and 45.2% respectively. These chains consist of Rayon spawns inside
requests. The [nested async chains](../../../evidence/README.md) run
different work and exercise the executor directly.

## Reproduce

The Linux runs used the same 8-vCPU KVM guest, AMD EPYC family 26 model
68, one thread per exposed core, Ubuntu 24.04.4 LTS, Linux
7.0.0-44-generic x86_64. No other benchmark or build ran on the guest.
The first series did not collect guest steal time. Host contention is
possible. The M2 Max runs had an exclusive benchmark checkout with eight
performance and four efficiency cores on Darwin 27.3.0, without pinning.
Rust 1.97.1, the checked-in lockfile and
revision [2d106fe](https://github.com/pwrdrvr/unslow/commit/2d106fe613289f4937609cdb36e538a660069a82)
pin the measured binaries' sources. Each file includes hashes, the host
description, the order, counters and latencies. Keep machine series separate.

From `regression/` use these commands to check the saved data and regenerate
the CSV and tables. No Rust build is needed to check the files.

```sh
python3 -B studies/ownership/derive.py --check
python3 -B studies/ownership/derive.py
```

To collect new data, use the measured revision in a separate checkout,
run `python3 -B run.py --build` in `regression/`, then run the following
commands on a quiet host. Each invocation must use a fresh output path.

```sh
python3 -B run.py runs/pair4.jsonl --workers 4 --blocks 8 --scale .12 --seed 261226 \
  --select rayon/hot rayon/chain rayon/find-middle rayon/short-request rayon/four rayon/tiny rayon/burst rayon/uniform \
           bridge/hot bridge/chain bridge/four bridge/find-middle bridge/short-request bridge/tiny bridge/uniform bridge/bimodal \
  --arms rayon session tokio-shared tokio-home unslow-shared unslow-home unslow-spare
python3 -B run.py runs/session-long.jsonl --workers 4 --blocks 12 --scale 12 --seed 261227 \
  --select rayon/short-request rayon/find-middle rayon/hot --arms rayon session
python3 -B run.py runs/bridge-long.jsonl --workers 4 --blocks 12 --scale 2 --seed 261227 \
  --select bridge/hot bridge/find-middle bridge/chain bridge/bimodal \
  --arms tokio-shared tokio-home tokio-pairs unslow-shared unslow-home unslow-pairs
python3 -B report.py runs/bridge-long.jsonl --basis placement
python3 -B report.py runs/bridge-long.jsonl --basis executor
```

The short screen contains 128 groups and 448 child processes. It helped
choose cases for longer runs. Some windows resolve less than a millisecond
of CPU. Avoid estimating kernel shares or rare tails from them. The
confirmations have 36 direct groups (72 processes) and 48 bridge groups
(288 processes) per host. Each group uses one new process per variant,
pairing within the block. Every second block reverses order. The
[report rules](../../README.md#reading-a-report) apply separately to each
metric. Selection and multiple comparisons can exaggerate apparent effects.

In [comparisons.csv](comparisons.csv), `base_*` and unsuffixed cost fields
are medians per variant. CPU, elapsed (`wall`), system and latency fields
are nanoseconds. Switches and system calls are counts per operation.
`delta`, `lo`, `hi`, `first` and `last` are percentages. `wins` counts
paired decreases. A blank indicates an unavailable or unresolved measure.
The executor screen omits any arm lacking its same-placement Tokio reference.
