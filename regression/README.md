# Scheduler regression lab

See [measured improvements and regressions](studies/README.md) and
[the workload map and prior failures](SOURCES.md).
The question for every row is how much process CPU it takes to deliver
the same useful result, how long the caller waits, and who pays when one
operation runs long. Keep the individual rows, especially the regressions.

This separate Cargo workspace keeps benchmark dependencies out of Unslow.
The lockfile pins Tokio 1.55.0, Rayon 1.12.0 and rayon-core 1.13.0.
Linux and macOS use the same Rust sources. Use Python 3.10 or later.
On a shared Federation host the runner verifies the active thread's
whole-machine reservation before building and throughout each process.
Check the plan and reserve that host before collecting timings.
On an ordinary host use a quiet machine. Separate build time from trials.

## Quick start

Run from `regression/`. A smoke pass checks results and process plumbing.
Put the output filename before list arguments such as `--workers`. Use a fresh file for each run.

```sh
python3 -B -m unittest
cargo test --locked
python3 -B run.py --smoke --workers 4 --plan
python3 -B run.py runs/smoke.jsonl --build --smoke --workers 4
python3 -B report.py --compact runs/smoke.jsonl
```

The default scale uses the original repetition counts where available and
12 process blocks. A full sweep is expensive. Select specific cases first.

```sh
python3 -B run.py runs/cost.jsonl --workers 1 4 8 --blocks 8 --scale .25 \
    --select probe/ping churn/wide backlog/tiny backlog/stalled backlog/alternating
python3 -B run.py runs/cpu.jsonl --workers 4 8 --blocks 8 --scale .5 \
    --select rayon/hot rayon/find-middle rayon/chain bridge/hot bridge/bimodal \
    --arms rayon session tokio-shared tokio-home unslow-shared unslow-home
python3 -B report.py runs/cpu.jsonl > runs/combined.csv
python3 -B report.py runs/cpu.jsonl --basis placement > runs/placement.csv
python3 -B report.py runs/cpu.jsonl --basis executor > runs/executor.csv
```

Quote patterns such as `'fair/*'`, `'churn/*'` and `'http/*'`. For a stopped run,
repeat its exact command with `--resume` and omit `--build`. The runner checks
the host description, order, inputs and hashes. Each JSON line after the
header is one complete group of processes. A failed child discards the
unfinished group. Rebuild after any Rust or lockfile change. Never combine
raw rows from different builds or machines into one pair.

## Two ways to keep ownership

**Async tasks.** The same workload module is compiled under two crate aliases.
`tokio` is the stock multi-thread runtime. `unslow` uses one worker per CPU
budget unit and a 100% busy target. `unslow4` uses four and 25%. Each enables
I/O and timers. The separate Unslow driver and coordinator consume process
CPU. The HTTP client always uses stock Tokio in its own process.

**CPU work.** Rayon owns the joins and iterator splits inside a CPU job.
In `rayon/*` the baseline enters the pool for every operation. The `session`
variant wraps a whole series in one outer `pool.install`. Inner calls use the
same Rayon pool. The injected, cold and periodic reference cases keep their
original placement. Do this only when a series is already available.

For concurrent requests, use the experimental [CpuLanes](src/cpu.rs)
adapter with either executor. Each submission carries one owned request.
Rayon can borrow from that request in a nested join or scope.

```rust
use unslow_regression::cpu::{CpuLanes, Placement};
use rayon::prelude::*;

fn main() -> Result<(), Box<dyn std::error::Error>> {

    let cpu = CpuLanes::new(4, Placement::Spare { width: 1 })?;
    let rt = unslow_regression::locality(4, 1);
    let answer = rt.block_on(cpu.call(7, || {
        let values = vec![10_u64, 11, 21];
        values.par_iter().sum::<u64>()
    }));
    assert_eq!(answer, 42);
    Ok(())
}
```

| CPU placement | At four Rayon threads | Purpose |
| --- | --- | --- |
| shared | One four-thread pool | Preserve ordinary inner parallelism |
| home | Four independent one-thread pools | Hold each stream on one CPU lane |
| pairs | Two two-thread pools | Keep one helper for nested parallelism |
| spare | Four one-thread pools | Move a whole root to a free lane if home is occupied |

`spare` checks other lanes only at submission when home is busy. If all
are occupied it queues at home. A stalled lane with an already queued
root can still delay it. No job can preempt an in-flight closure. Use bounded
request concurrency. A one-worker lane serializes inner CPU work and cannot
make a blocking dependency on a second concurrent closure safe.
These pools are additional to the async threads. A worker setting of four
means four Rayon threads and a budget of four async workers in a bridge
comparison. There is no OS quota or affinity claim.

## Reading a report

* CPU and wall are nanoseconds per operation. CPU combines user and system
  time for the measured process. HTTP separately records server CPU and
  client CPU. The measured interval includes serial gaps, driver work,
  sample collection and validation inside the workload. Build and pool
  construction are outside. The direct Rayon and bridge cases warm up.
  The original Tokio probe includes its own workload setup. See
  [the case definitions](workloads.py) before comparing units.
* Primary and secondary p50, p95, p99 and p99.9 are per-process nearest ranks
  in nanoseconds. Reported values are medians of those ranks. The second
  distribution may be heavy jobs, first results, completion times or
  timer delays. Worker counters in `cumulative` have runtime lifetime scope,
  including any warm-up. They are diagnostic only.
* Every second block reverses arm order within each case and width.
  Deltas are medians of paired percentage changes. Positive costs more.
  Nonparametric median intervals use the binomial sign distribution with
  at least 95% coverage per metric. Fewer than six blocks cannot resolve
  such an interval. The first and last columns split trials by which
  program ran first. The intervals assume independent blocks, with no
  correction for selecting cases or multiple comparisons.
* The screen uses ±5% for CPU and wall, ±10% for p50 and p99 in both
  distributions. A direction must clear the band and agree in both
  balanced orders. A win needs all other gates inside or better than
  their bands. A CPU saving with a slower tail is a tradeoff. A wide
  interval stays open. Fewer than 100 observations in either tail,
  any lost arrivals, and smoke tests preclude a win. Treat p99.9
  as diagnostic. Rerun with much longer windows for tail decisions.
* For the bridge, combined compares against Tokio with one shared Rayon pool.
  Placement compares against the same executor and a shared pool. Executor
  compares against Tokio with the same CPU placement. This distinction
  identifies which change helped. A different admission policy can change
  actual work on early exit, cancellation and background-load tests.

### Linux guest contention

The runner samples the [aggregate CPU line in /proc/stat](https://man7.org/linux/man-pages/man5/proc_stat.5.html)
around each complete group. When available, `machine_steal_pct` is stolen
ticks divided by total ticks across those windows, expressed as a percentage.
The first eight counters include steal. The two guest fields overlap other
counters and are excluded. The full report includes `machine_windows` and
`max_window_steal_pct`. A short window may have no usable ticks. Missing
data means unknown. These machine-wide observations include all variants
and child startup, cover CPUs outside a process's affinity mask, and cannot
be charged to any one arm. They never adjust times or exclude results.
Repeat a noisy run on a quiet guest before attributing a difference.
