# Unslow

A locality-first Rust executor for `Send` futures. Nested tasks normally
run on their parent's queue. A woken task returns to its last owner.
Idle workers park. A coordinator can move batches when a queue grows,
work waits too long, or a poll stalls. There is no idle-worker search
for work.

**You can try it by changing one Cargo dependency.** Many applications can
keep `#[tokio::main]`, `tokio::spawn`, nested joins, timers and sockets.
The [Linux compatibility run](compat/tokio/README.md) passed 1,543 of
1,557 unchanged cases, including all 14 integration cases. Twelve
assertions failed and two cases timed out. Treat this as an experimental
runtime and test your application before switching.

[Try it](#try-it) · [Execution boundaries](#what-runs-where) ·
[Results](#performance-and-limits) · [Benchmark](#matched-benchmark) ·
[Design](docs/runtime.md) · [Task safety](docs/tasks.md)

## Try it

Change the dependency in your application's `Cargo.toml` and commit the
resulting lockfile. Many clients can keep their
[existing feature lists](compat/tokio/profiles/README.md), including
`rt,macros,time` for a caller-driven application. The `full` configuration
below enables file, process and signal support and a Tokio context for
cooperative channel budgets.

```toml
[dependencies]
tokio = { package = "unslow", git = "https://github.com/pwrdrvr/unslow.git", features = ["full"] }
```

This application also runs unchanged on crates.io Tokio 1.55.0.

```rust
#[tokio::main(flavor = "multi_thread", worker_threads = 4)]
async fn main() {
    let task = tokio::spawn(async {
        let child = tokio::spawn(async {
            tokio::time::sleep(std::time::Duration::from_millis(1)).await;
            21
        });
        2 * child.await.unwrap()
    });
    assert_eq!(task.await.unwrap(), 42);
}
```

From this checkout, run the tests and a TCP request with a nested task.
The example prints `response = 42`.

```sh
cargo test --locked --all-features
cargo run --locked --features tokio --example loopback
```

### Configure the worker pool

The default library has no dependencies. To try the adapter in one module,
keep the ordinary package name and add a local import.

```toml
[dependencies]
unslow = { git = "https://github.com/pwrdrvr/unslow.git", features = ["tokio"] }
```

The settings below create four owner queues and 16 worker threads.

```rust
use unslow as tokio;

fn main() -> std::io::Result<()> {
    let rt = tokio::runtime::Builder::new_multi_thread()
        .cpu_budget(4)
        .threads_per_cpu(4)
        .busy_target(25)
        .enable_all()
        .build()?;
    let value = rt.block_on(async {
        tokio::spawn(async {
            let child = tokio::spawn(async { 21 });
            2 * child.await.unwrap()
        }).await.unwrap()
    });
    assert_eq!(value, 42);
    Ok(())
}
```

An explicit `worker_threads(4)` gives four workers and four owners. The
default pool allocates four workers per available CPU and one owner per
CPU. Reserves park until needed. A 25% busy target describes how many
workers normally poll. It does not throttle the process to 25% CPU.

For comparison, `.cpu_budget(4).threads_per_cpu(1)` creates four workers
for the same four owners. The [configuration guide](docs/runtime.md)
shows how the multiplier, physical threads and busy target interact.

If your `block_on` caller submits a large wave of expensive, independent
jobs, try [`.block_on_batching(false)`](experiments/roots/README.md).
It spreads those submissions across owners. Leave grouping enabled for
small jobs. The async body and nested task placement stay the same.

## What runs where

The [same loopback application](examples/shared/round_trip.rs) is compiled with
both imports in [the compatibility test](tests/compatibility.rs). The
[placement checks](compat/tokio/identity.rs) distinguish Unslow jobs from
driver tasks, including under `#[tokio::main]` and `#[tokio::test]`.

| Code path | Executor |
| --- | --- |
| Aliased `tokio::spawn`, `Handle::spawn`, `Runtime::spawn`, `JoinSet::spawn` | Unslow owner queues |
| Pool I/O readiness and timers | A dedicated Tokio driver. Unslow continues polling the application's socket and timer futures. |
| Direct calls to stock `tokio::spawn` inside dependencies | The current stock Tokio runtime, normally the dedicated driver when called from an Unslow pool task |
| Tokio channels, locks and semaphores | The library supplies the primitive. The task using it remains on its own executor. |
| `new_current_thread()` | One caller of `Runtime::block_on` at a time drives the Unslow queue. With Tokio enabled it also drives the reactor. |
| `LocalSet`, `LocalRuntime::spawn_local` | Tokio polls the local futures on their caller. Ordinary aliased spawns still go to Unslow. |
| `spawn_blocking` | Tokio's blocking pool, with the originating Unslow handle entered |

Changing one dependency name leaves transitive dependencies on their
original executors. A stock Tokio handle alone cannot redirect their spawns.
See [the compatibility inventory and exceptions](compat/tokio/README.md).

A framework can run its own connection task on the dedicated Tokio thread.
Application code called there can use the Unslow alias to spawn work on
the owner pool. The [Axum HTTP test](regression/applications/axum/README.md)
checks this path and an explicit handle using one service implementation.
The connection itself stays on the driver, so long
synchronous handlers can delay other connections and timers. On unrelated
threads, pass an Unslow `Handle` explicitly.

With the `tokio` feature, choose `enable_time()` for timers alone,
`enable_io()` for sockets alone, or `enable_all()` for both. To register a
nonblocking socket from synchronous code, use a short scope such as
`let stream = { let _guard = rt.enter(); tokio::net::TcpStream::from_std(socket)? };`.
Both `Runtime::enter()` and `Handle::enter()` select the current Unslow
runtime and its optional driver. Drop nested guards in reverse order.

`tokio::task::JoinSet` under this alias uses Unslow tasks and a completion
queue. Dropping it aborts unfinished tasks. `abort_all` leaves the results
available to `join_next`, while `detach_all` lets the tasks finish independently.
`tokio::task::spawn_blocking` returns an Unslow join handle around the
blocking job. Aborting the handle cannot interrupt a started closure.
Pool workers can use `task::block_in_place` for a synchronous section that
borrows local state. Unslow lends the queue to a reserve or starts a reusable
replacement. Calling it on a current-thread runtime or in a local set panics.

With `new_current_thread()`, queue processing pauses between calls to
`Runtime::block_on`. A handle's `block_on` drives its own root future only.
Use `separate_driver(true)` for independent timer and socket progress.
The optional `test-util` feature supports virtual time on the caller-driven
reactor, including `start_paused(true)`.

To inspect a stuck task, the optional [task dump](compat/tokio/dump/README.md)
samples a wait site and the submission location on the task's owner.
It requires `taskdump` and `--cfg tokio_unstable` and stays out of `full`.
A dump can trigger another poll, so use an independent timeout for a
potentially blocked task.

For serial, nonblocking sockets, try letting the caller drive I/O and
the task queue together. In a [loopback connection test](compat/tokio/accept/README.md)
this reduced CPU per connection by 42–50% compared with the four-worker
Unslow pool. Tokio's own caller was still slightly cheaper. Keep long
computations and blocking calls off that thread.

For sustained socket traffic on a single queue owner, the optional
`io_batching(true)` builder setting lets the driver briefly wait while
the worker drains a busy queue. It defaults to off because it can delay
unrelated timers and I/O. See the [socket and timer study](experiments/echo/README.md).

## Performance and limits

**Some workloads use substantially less CPU. Others run slower.** Across
[two runs of the upstream suite](compat/tokio/dec27/PERFORMANCE.md), 27
of 128 scheduler settings reduced CPU and elapsed time by at least 5% in
every pair on both runs. Three met every improvement target, including
latency. The repeat had 38 settings with a confirmed regression.

**HTTP results measure loopback.** Every load generator ran on the
same guest as its server. [CPU masks overlapped](experiments/http/DEMAND.md#all-of-these-clients-ran-on-the-server-guest)
in 5,984 of the 8,224 larger trials. These measurements cannot establish
capacity or tails with a separate client machine.

**[Download the HTTP explorer](https://github.com/pwrdrvr/unslow/raw/refs/heads/main/experiments/http/wide/results/unslow-http.zip)** · Unzip
and open `unslow-http.html` in a browser. It contains 8,224 HTTP
launches on 32-vCPU Intel, AMD and Graviton3 guests. Compare two
randomized orders, change the stock Tokio baseline, inspect system time
and check [connection reuse](experiments/http/EXPLORER.md).
The [load analysis](experiments/http/DEMAND.md) separates short,
uncapped throughput measurements from latency at the same offered rate.
The [dispatch model](experiments/dispatch/README.md) shows when an
extra worker can reduce queueing time.

| Workload | What the measurements show |
| --- | --- |
| [Chains and fanout](experiments/platform/README.md#which-results-held-on-all-three-machines) | Both Unslow pools beat Tokio on all pinned four- and eight-core chain pairs on Intel, AMD and Graviton3. Both lost the single-core fanout comparisons under the same limits. |
| [Short independent tasks](experiments/grain/README.md) | Grouping eight tiny calculations saved 68% CPU at eight CPUs. Applying the same grouping to 128 expensive items increased elapsed time by 357%. |
| [Blocked owner](experiments/rescue/README.md) | A shorter rescue cooldown reduced a four-owner child start p99 from 1.56 to 0.94 ms. Tokio reached 0.08 ms. A blocked poll itself cannot be preempted. |
| [Serial loopback I/O](compat/tokio/accept/README.md) | Caller-driven I/O reduced CPU per connection by 42–50% relative to the Unslow pool. Tokio's caller was slightly cheaper. |
| [HTTP with oha](experiments/http/README.md) | In two four-worker runs a basket service with child tasks used 11% less combined CPU and handled 15–16% more requests/s. Its p99 rose 28–31%. |
| [Running oha on Unslow](experiments/http/wide/results/intel-clients/README.md) | On 32 Intel vCPUs, every 64 KiB transfer comparison finished sooner and used more combined CPU. The three-worker client usually lost throughput. |
| [32-vCPU HTTP](experiments/http/wide/README.md) | At 32 workers, longer 64 KiB echo improved throughput, combined CPU and p99 in all 16 pairs each on [Intel](experiments/http/wide/results/intel/README.md), [AMD](experiments/http/wide/results/amd/README.md) and [Graviton3](experiments/http/wide/results/arm/README.md). At 25k requests/s on Intel, CPU rose 19–20%. |
| [Worker count](experiments/http/wide/results/intel-followup/README.md) | Eight stock workers beat 32 Unslow workers for echo throughput in 15/16 Intel pairs. At matched widths the basket service improved with Unslow. One stock event loop per worker saved more CPU still. |
| [8 GiB uploads](experiments/http/wide/results/intel-transfers/README.md) | At 32 workers on Intel, Unslow saved 11% combined CPU and increased throughput 54–56%. With each pool sized for throughput in a separate order, CPU fell 6–7%, throughput fell 2–3% and p99.9 rose 31–144%. |
| [Graviton3 uploads](experiments/http/wide/results/arm-transfers/README.md) | With each pool sized for throughput in a separate order, Unslow served 6.5–7% more uploads/s at 16% less combined CPU. p99.9 rose 68–88%. |
| [Long transfers with two clients](experiments/http/wide/results/intel-bulk/README.md) | With 32 workers, CPU, throughput and p99 improved together for uploads and streaming echo in 64/64 Intel pairs. Downloads ran faster at higher CPU cost in 32/32. Eight Tokio workers beat 32 Unslow workers on throughput in 62/64 upload and echo pairs. |
| [HTTP service with a price lookup](experiments/http/wide/results/intel-service/README.md) | With eight child tasks per request and 16 workers, Unslow saved 8% combined CPU at 125k requests/s and cost 19–20% more at 50k/s. Computing inline used less CPU on both runtimes. |
| [Pingora 0.9.1](experiments/http/wide/results/intel-proxy/README.md) | With 128 persistent clients and a separate upstream pool key per client, both runtimes were fastest at 16 workers. Combined CPU fell 26–27% with Unslow. Rate rose 1.7% and 6.5% in two randomized orders. |
| [Pingora reverse proxy](experiments/http/proxy/README.md) | Four-worker Unslow used 18–24% less proxy CPU per reply in two randomized runs. Throughput fell 8–10% and p99 rose about 30%. |
| [HTTP/1.1 keep-alive](experiments/http/KEEPALIVE.md) | All 3,792 original direct runs matched the planned socket count. A separate Pingora trial kept both legs at 20 connections. Combined CPU fell in 16/16 pairs and throughput improved in 9/16. |
| [Local joins](experiments/one-owner/README.md) | Avoiding redundant wakeups reduced CPU per job by 23–25% on the native current-thread path. Stock Tokio's current-thread runtime still used less CPU for this workload. |

The [1, 4 and 8 CPU results](experiments/one-owner/POOLS.md) show the
latest pool checks on one shared Linux guest. The [study index](docs/studies.md)
links the full results, machine code,
system calls, settings and rejected experiments. Each study identifies
its own source revisions. The [measurement protocol](evidence/README.md)
explains which comparisons use equal polling budgets.

## Matched benchmark

On macOS or Linux with Python 3, run from the repository root.

```sh
cargo build --locked --release --features tokio --example compare
python3 scripts/bench.py --repeat 6 --out results.csv
python3 scripts/bench.py --summary results.csv --repeat 6 --cpus 1 4 8 --scale 1
```

All variants share [one async workload implementation](examples/shared/work.rs).
Each process warms its pool, measures a fixed number of jobs, then verifies every
result. CSV output includes process user and system CPU time, context switches,
throughput, tail latencies, thread changes and Unslow's actual transfer counts.
`unslow1` and `unslow4` have the same normal polling budget. The latter has
three parked reserves per owner. Use `--profiles chain fanout --repeat 3`
for a shorter comparison.

A blocked poll cannot be preempted. A reserve can take over the owner's queue
after the stall threshold, or the coordinator can send waiting work to another
progressing owner. There is no guaranteed progress when every worker is blocked.
The CPU budget is a scheduling target. A CPU-heavy poll can look blocked, and the
superseded poll may overlap with its replacement until it returns.

## Progress and accounting checks

```sh
cargo run --release --locked --example rescue -- 100
cargo run --release --locked --example calibrate
```

The rescue probe measures spawn to first child poll. The parent starts a
synchronous receive with a 20 ms timeout just after spawning. `before_fuse`
counts successful receives. The child can signal before the parent begins
waiting. The latency distribution includes timeouts. Every setting runs the
requested number of attempts after two warmups on the same pool, in fixed
engine order. One-worker controls must wait out every timeout.
The calibration compares 200,000 OS yields, 200,000 async yields on one task,
and 500 ms of idle time for each pool at budget eight. Kernel entries,
context switches and system CPU measure different things.

The [transfer cooldown study](experiments/rescue/README.md) covers seven
schedules where a recent transfer delayed a second rescue. With four
owners and 128 queued children, median p99 time to first poll fell from
1.56 ms to 0.94 ms on U1. Tokio reached 0.08 ms on that workload. A
single blocked parent with one child gives different results.

A rescue can also leave a helper with too many long-lived clients. The
[post-rescue comparison](experiments/balance/README.md) includes two
copies of the same baseline so you can see run-to-run variation. Returning
work evened out some poll counts without a consistent improvement in
process CPU and elapsed time. We kept the original policy.

## Tokio and Rayon regression lab

The [separate regression workspace](regression/README.md) exercises async,
CPU-only and mixed workloads. The [workload inventory](regression/SOURCES.md)
maps the prior regressions, including transient bursts, alternating costs,
bounded depth-first work, early exit, dependency chains and low-rate latency,
to runnable cases. The lab pins crates.io Tokio 1.55.0 and Rayon 1.12.0.
These controls add no dependencies to the core library.

Verified on Linux x86-64 with Rust 1.97.1 at `2d106fe`. All 10 Python checks
and the Rust tests including the doctest passed. The rebuilt four-worker smoke
test completed 131 groups and validated all 475 process results. This smoke
test checks execution and output consistency. Use repeated blocks for timings.

```sh
cd regression
python3 -B -m unittest
cargo test --locked
python3 -B run.py runs/smoke.jsonl --build --smoke --workers 4
python3 -B report.py --compact runs/smoke.jsonl
```
