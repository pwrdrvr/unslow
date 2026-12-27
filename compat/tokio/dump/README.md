# Inspecting an Unslow task at its wait site

The original [example inventory](../README.md) reported that Unslow
could not build the optional Tokio dump example. The new `taskdump`
feature runs the **unchanged** application and can show which Unslow
jobs are waiting inside application code. It has its own job registry
and adds synchronization. Leave it off for timing runs.

## Using it

Select `features = ["full", "taskdump"]` on the Unslow dependency
and compile with `RUSTFLAGS="--cfg tokio_unstable"`. The feature also
works with a narrower `rt` build. The sample below uses time support.

```rust
use unslow as tokio;
use std::time::Duration;

async fn inspect() -> Result<(), tokio::time::error::Elapsed> {
    let handle = tokio::runtime::Handle::current();
    let snapshot = tokio::time::timeout(Duration::from_secs(2), handle.dump()).await?;
    for job in snapshot.tasks().iter() {
        eprintln!("task {}\n{}", job.id(), job.trace());
    }
    Ok(())
}
```

The normal owner polls each job. During the requested poll, Unslow
samples the first use of the context waker's clone or wake operations
on that thread. For example, a task registering a fresh waker on a
barrier can expose the application stack that brought it there.
`trace.backtrace()` returns `None` if the poll never uses that waker.
The future type and `trace.spawned_at()` remain available. Include
debug symbols for useful locations. Treat traces as sensitive because
they can disclose source paths, types and function names.

This is an advisory sample. A dump can wake a sleeping future and
change timing. Multiple requests can share an answer. A task can end
or enter `block_in_place` during collection. A nonreturning poll or a
blocking park callback may stall a dump. Put the timeout on a runtime
that can make progress independently in that case. Dropping a request
does not cancel jobs. The snapshot excludes local futures, blocking
pool closures and jobs created inside a stock Tokio dependency. Each
idle pool driver also receives an explicit responsiveness check.
`snapshot.idle_workers()` reports the responding threads and delays.
There are no periodic checks for diagnostics, and no responses from
reserve threads or caller-driven queues.

## What passed on Linux

The example and tests come from the [pinned source set](../sources.sha256)
at `50f229db`. Both use their original source files. Their manifest
names the application dependency `tokio` and selects either Tokio
1.55.0 or the [recorded Unslow build](tree.sha256). Rust 1.97.1,
Linux x86-64, debug test builds, `full` plus `taskdump`, and
`--cfg tokio_unstable` were used for both.

| Check | [Tokio](stock.json) | [Unslow](unslow.json) |
|---|---:|---:|
| Fresh example process, SIGINT, two distinct job IDs, two application stacks and clean exit | 10/10 | 10/10 |
| Original optional tests, one process per test | 11/11 | 9/11 |
| Separate two-assertion control | [2/2](stock-names.json) | [2/2](unslow-names.json) |

Both stacks in every example run contained `dump::main` application
frames `a`, `b`, `c` and a barrier frame. The [runner](exact.py)
rejects duplicate IDs in each dump. It strips the submission fallback
when checking frames. The saved records contain counts and frame flags,
without raw source paths or task IDs.

The two original failures were `current_thread` and `multi_thread`.
At lines 55 and 93 of `tokio/tests/dump.rs` they require the literal
symbol `tokio::task::yield_now`. The application alias leaves
`unslow::task::yield_now` in the binary. The [control](names.py) checks
the original failure messages and native symbols, then rebuilds a
separate copy changing those two substring checks to
`::task::yield_now`. All application frame assertions remain intact.
The failures remain in the exact count. The foreign local-runtime case
checks that the local job stays on its caller and that an observer on
another thread sees zero jobs. It does not establish local stack capture.

These opt-in checks are separate from the historical 1,557-case suite
and the original example totals. They establish a useful diagnostic
path, with no timing or complete backtrace-equivalence claim.

## Reproduce

Verify the saved outcomes and rejection of incomplete records offline
with Python 3.11 or later.

```sh
d=compat/tokio/dump
python3 -B "$d/replay.py"
python3 -B -m unittest discover -s "$d"
```

For a fresh Linux run, use this revision, set `TOKIO_REPO` to a local
repository containing the pinned commit and choose fresh output paths.
The manifest step primes the locked registry packages before the two
isolated projects compile offline. The signal harness targets only
the child it spawned. The generated directories contain private logs.

```sh
set -eu
d=compat/tokio/dump
src=target/dump-input
out=target/dump-exact
sha256sum --quiet -c "$d/tree.sha256"
python3 -B compat/tokio/stage.py --git "$TOKIO_REPO" "$src"
(cd "$src" && cargo fetch --locked)
python3 -B "$d/exact.py" "$src/source" compat/tokio/Cargo.lock . "$out" stock,unslow 10
python3 -B "$d/names.py" "$src/source" "$out"
python3 -B "$d/replay.py" --source "$src/source" --data "$out"
RUSTFLAGS="--cfg tokio_unstable" cargo test --locked --features full,taskdump --test taskdump
```

The replay expects these specific outcomes, including the two misses.
For later revisions inspect the logs if a case changes. The per-build
binary hashes tie the controls to their original run. Rebuilding in a
different folder can change debug paths and those hashes.
