# Unslow

An experimental Rust executor for ordinary `Send` futures. Each spawned task
inherits its parent's queue. An external wake returns to that queue. Idle
workers wait on condition variables. A coordinator only intervenes on observed
queue pressure, queue age, or a stalled poll with work waiting behind it.

## Try it

```sh
cargo test --locked --all-features
cargo run --locked --features tokio --example loopback
```

The default library has no dependencies. With feature `tokio`, an application
module can alias Unslow and keep its async body unchanged.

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

The [same loopback application](examples/shared/round_trip.rs) is compiled with
both imports in [the compatibility test](tests/compatibility.rs). The optional
driver runs a stock current-thread Tokio runtime on a separate OS thread for
sockets and timers. Code compiled against stock `::tokio::spawn`, including in
third-party dependencies, still schedules on Tokio. Entering a driver context
does not change that. Use an explicit builder instead of `#[tokio::main]`.

`tokio::task::JoinSet` under this alias uses Unslow tasks and a completion
queue. Dropping it aborts unfinished tasks. `abort_all` leaves the results
available to `join_next`, while `detach_all` lets the tasks finish independently.
With `enable_all()`, `tokio::task::spawn_blocking` delegates to the driver's
blocking pool and returns a stock Tokio join handle. An alias-based spawn
inside the closure submits back to Unslow. A started blocking closure cannot
be interrupted by aborting its handle.

## Matched benchmark

On macOS or Linux with Python 3, run from the repository root.

```sh
cargo build --locked --release --features tokio --example compare
python3 scripts/bench.py --out results.csv
python3 scripts/bench.py --summary results.csv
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
