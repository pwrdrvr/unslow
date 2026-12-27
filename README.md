# Unslow

An experimental Rust executor for ordinary `Send` futures. Nested tasks
inherit their parent's queue. External wakes return to the last poll owner.
Idle workers park. A coordinator moves work on observed queue pressure,
queue age, or a stalled poll with work waiting behind it. If a transfer
separates two tasks that repeatedly wait for each other's replies, a sender
can [bring its peer back](docs/runtime.md#when-work-moves).

The [Tokio compatibility check](compat/tokio/README.md) runs unchanged
application and test sources with a dependency alias. On Linux, the
original run passed 1,543 of 1,557 cases. The [Cargo feature run](compat/tokio/profiles/README.md)
passed 1,542. A four-worker socket test timed out. Isolated repeats
found an intermittent timeout with both Unslow versions.
The [matched comparison](evidence/compatibility/README.md)
includes CPU, throughput and tail regressions as well as wins.
In the [original Tokio scheduler suite](compat/tokio/PERFORMANCE.md),
Unslow reduced CPU and elapsed time by at least 5% across all six pairs
in 34 of 128 settings. There were confirmed regressions in 35 settings,
including two of those 34. See the [full results](compat/tokio/TABLES.md).
In a [repeat with the later scheduler](compat/tokio/dec27/PERFORMANCE.md),
30 settings cleared the CPU and elapsed targets. Across both runs, 27
cleared those two targets and three cleared every improvement threshold.
At four workers the repeat cut chain CPU by 51.5% and p99 by 75.5%,
while median latency rose 28.8%.

Two later changes target specific costs. [External submission](experiments/admission/README.md)
reduced CPU by 88% for large waves of short requests on a Linux guest.
Some smaller, expensive waves used more CPU. [Peer recovery](experiments/peers/RECOVERY.md)
reduced eight-pair runs exceeding 500 ms from 15 of 60 to zero in an
unchanged application. A sender switching to synchronous replies still
needed a stall rescue.

If an application can yield after a reply and before a long calculation,
[the queue order matters](compat/tokio/REPLIES.md). With one worker and
that yield, 180,000 sampled replies all arrived in under 100 µs after
the fix. Without a yield they all took at least 100 µs. Two of the
four-worker cases still had worse p99.9 after the fix.

The [three-processor comparison](experiments/platform/README.md#which-results-held-on-all-three-machines)
covers 2,268 processes on [Intel](experiments/platform/INTEL.md),
[AMD](experiments/platform/AMD.md) and [Graviton3](experiments/platform/ARM.md).
Both Unslow pools beat Tokio on every pinned four- and eight-core chain
pair. They lost every single-core fanout pair under the same CPU, rate
and tail limits. With one worker per core, 8 of 21 settings won on all
three hosts. With four workers per core, 9 won. The extra workers
helped most when a poll blocked.

For a single cooperative I/O worker, [driving the reactor on the
caller](experiments/caller/README.md) reduced CPU and tail latency in
the loopback echo test. A [synchronous-root variant](compat/tokio/DRIVER.md)
kept the same HTTP request code. It reduced server CPU on both ping
loads, but p99 rose at 60,000 requests/s.
[Bounding reactor deferrals](compat/tokio/TURNS.md) improved caller CPU
and p99 on groups of yielding tasks. Tokio still used about half as much
CPU on that workload.

In [one-worker fanout](experiments/fanout/README.md), increasing the number
of outstanding children from nine to ten per client changed Tokio's p99.9
from 229 µs to 6.35 ms. The trace separates time before a child completes
from time waiting to observe its result in order. Unslow kept p99.9 below
300 µs in that pinned comparison but had a higher p99 at widths 10 and 16.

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

When independent calculations are already available together, the
[task size study](experiments/grain/README.md) shows a small application
change that helped both runtimes. Grouping eight tiny items per task saved
68% CPU on Unslow at eight CPUs. With only 128 expensive items per wave
it left too little parallel work and increased elapsed time by 357%.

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

To keep existing application imports and entry points, give the dependency
the name `tokio` in Cargo. Many clients can also keep their
[existing feature lists](compat/tokio/profiles/README.md), including
`rt,macros,time` for a caller-driven application. The `full` configuration
below enables file, process and signal support and a Tokio context for
cooperative channel budgets.

```toml
[dependencies]
tokio = { package = "unslow", git = "https://github.com/pwrdrvr/unslow.git", features = ["full"] }
```

The same application body works with crates.io Tokio 1.55.0.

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

An explicit `worker_threads(4)` gives four workers and four owners. The
default pool allocates four workers per available CPU and one owner per
CPU. Reserves park until needed. A 25% busy target describes how many
workers normally poll. It does not throttle the process to 25% CPU.

### What runs where

The [same loopback application](examples/shared/round_trip.rs) is compiled with
both imports in [the compatibility test](tests/compatibility.rs). The
[placement checks](compat/tokio/identity.rs) distinguish Unslow jobs from
driver tasks, including under `#[tokio::main]` and `#[tokio::test]`.

| Code path | Executor |
| --- | --- |
| Aliased `tokio::spawn`, `Handle::spawn`, `Runtime::spawn`, `JoinSet::spawn` | Unslow owner queues |
| Pool sockets, timers and dependency calls compiled against crates.io Tokio | A dedicated Tokio driver, normally one thread |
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
