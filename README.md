# Unslow

An experimental Rust executor for ordinary `Send` futures. Each spawned task
inherits its parent's queue. An external wake returns to that queue. Idle
workers wait on condition variables. A coordinator only intervenes on observed
queue pressure, queue age, or a stalled poll with work waiting behind it.

See the [scheduling policy](docs/runtime.md), [task and wake protocol](docs/tasks.md),
[measurements and regressions](evidence/README.md),
[CPU scaling study](regression/studies/scaling/README.md) and
[machine-code and kernel checks](evidence/kernel/README.md). Four and eight
CPU chain and fanout cases at `3a56fa5` were faster and used less CPU on all
three Linux hosts. One-CPU performance varied. Socket echo and uneven
batches had visible tail-latency regressions. The [sibling burst study](experiments/bursts/README.md)
measures later changes and explains a cooldown that delayed an unrelated
request. The [adjacent-width comparison](experiments/bursts/BOUNDARIES.md)
checks when it makes sense to share a group with idle workers. The
[follow-up](experiments/bursts/INCREMENTAL.md) measures the costs of
activating many helpers for one extra item. A [300-triple test](experiments/bursts/FRESH.md)
checks how often a new request hits a long wait.

The [comparison at `5ac68ac`](experiments/bursts/RELEASE.md) includes the
driver bridge and separate CPU affinity controls. With four or eight CPUs
Unslow improved chain CPU and throughput. At one CPU the chain win
disappeared. See [transfer size and sampling interval](experiments/bursts/TUNING.md)
for the CPU cost of waking helpers and the effect on rescue time.
Use the included workloads to check your mix.

## Try it

```sh
cargo test --locked --all-features
cargo run --locked --features tokio --example loopback
```

The default library has no dependencies. To use the optional Tokio adapter
in a separate application, add the Git dependency to `Cargo.toml` and check
your lockfile into source control.

```toml
[dependencies]
unslow = { git = "https://github.com/pwrdrvr/unslow.git", features = ["tokio"] }
```

A module can alias Unslow and keep its async body unchanged.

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

If your entire application only uses the supported surface, Cargo can make
the alias for you. With the following dependency instead of the one above,
omit `use unslow as tokio;` and keep the explicit runtime builder.

```toml
[dependencies]
tokio = { package = "unslow", git = "https://github.com/pwrdrvr/unslow.git", features = ["tokio"] }
```

The [same loopback application](examples/shared/round_trip.rs) is compiled with
both imports in [the compatibility test](tests/compatibility.rs). The optional
driver runs a stock current-thread Tokio runtime on a separate OS thread for
sockets and timers. Code compiled against stock `::tokio::spawn`, including in
third-party dependencies, still schedules on Tokio. Entering a driver context
does not change that. Use an explicit builder instead of `#[tokio::main]`.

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
With either driver enabled, `tokio::task::spawn_blocking` delegates to the driver's
blocking pool and returns a stock Tokio join handle. An alias-based spawn
inside the closure submits back to Unslow. A started blocking closure cannot
be interrupted by aborting its handle.

For sustained socket traffic on a single queue owner, the optional
`io_batching(true)` builder setting lets the driver briefly wait while
the worker drains a busy queue. It defaults to off because it can delay
unrelated timers and I/O. See the [socket and timer study](experiments/echo/README.md).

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
