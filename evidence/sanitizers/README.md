# Socket registration under ThreadSanitizer

**The optional Tokio build has an unresolved ThreadSanitizer result.**
The same warning appears in a [stock Tokio control](stock_separate.rs)
that never calls Unslow. The default executor completed its run without
a report. None of these observations establishes race freedom.

Tested [5ac68ac](https://github.com/pwrdrvr/unslow/tree/5ac68ac41cb508f8886e7cc4dbc556df8305876f) on Linux
x86-64 with Rust 1.103.0-nightly (`6f5af70d5`, 2026-12-25), LLVM 23.1.8
and locked Tokio 1.55.0. Each run rebuilt the standard library with the
selected [Rust sanitizer](https://doc.rust-lang.org/unstable-book/compiler-flags/sanitizer.html).
These are debug unit and integration tests without doctests. No race
suppressions were used.

| Build | Passing tests | Warnings | Cargo result |
| --- | ---: | ---: | --- |
| AddressSanitizer, all features | 73 | 0 | Pass |
| ThreadSanitizer, default | 60 | 0 | Pass |
| ThreadSanitizer, all features | 73 | 19 | **Failed** in `compatibility` (7) and `enter` (12) |

In each of those 19 reports, one stack includes Tokio's
`RegistrationSet::allocate` at `src/runtime/io/registration_set.rs:63`.
The other includes `dispatch_event` at `src/runtime/io/driver.rs:454`
(4 reports, setting readiness) or line 455 (15, waking waiters).
The sanitizer reported concurrent access to memory initialized during
registration. Successful socket reads alone cannot settle that report.

## Narrower checks

* Repeating just the [Unix socket entry test](../../tests/enter.rs) in
  three fresh processes produced 10, 7 and 12 warnings. Each test checks
  four driver configurations. Each read returned 42.
* The dedicated-driver control runs Tokio's current-thread runtime on one
  thread. The other registers nonblocking Unix sockets through the handle
  and reads through `Handle::block_on`. All 64 reads per process returned
  42. Three fresh processes produced 14, 14 and 12 warnings with the same
  registration and event dispatch frames. No report in these three runs
  had an Unslow frame.
* Two preliminary multithreaded Tokio controls, one run apiece, returned
  without a report. One ran the entry test with Tokio's builder, the other
  ran eight [TCP round trips](../../examples/shared/round_trip.rs).
  The controls have different driver placement and sample counts. Warning
  counts depend on scheduling and report deduplication. They cannot be
  converted into failure rates.

The control narrows the issue to a path reproducible without Unslow's
task cells, borrowed wakers or scheduling policy. This leaves open whether
the tool missed synchronization or the reported accesses need a code
change. Treat the all-feature result as a failure when evaluating the
optional driver. No change to production synchronization was made on the
basis of these reports.

## Replay

Use a Linux checkout containing the measured commit, a matching Rust
nightly with `rust-src`, and an empty scratch directory. From the repository
root the following commands keep the stock control out of the library's
normal test inventory. Run the commands individually to see each exit code.
A diagnostic can make Cargo exit nonzero even after all assertions pass.

```sh
root=$PWD
mkdir -p "$root/target"
scratch=$(mktemp -d "$root/target/sanitizers.XXXXXX")
git archive 5ac68ac Cargo.toml Cargo.lock README.md src tests examples | tar -x -C "$scratch"
cd "$scratch"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=1
run_instrumented() {
    kind=$1
    shift
    RUSTFLAGS="-Zsanitizer=$kind" RUSTDOCFLAGS="-Zsanitizer=$kind" \
        CARGO_TARGET_DIR="$PWD/target-$kind" \
        cargo +nightly test -Zbuild-std --target x86_64-unknown-linux-gnu --locked "$@"
}
run_instrumented address --all-features --tests --no-fail-fast -- --test-threads=2
run_instrumented thread --tests --no-fail-fast -- --test-threads=2
run_instrumented thread --all-features --tests --no-fail-fast -- --test-threads=2
cp "$root/evidence/sanitizers/stock_separate.rs" tests/
for trial in 1 2 3
do
    run_instrumented thread --all-features --test stock_separate -- --test-threads=1
done
for trial in 1 2 3
do
    run_instrumented thread --all-features --test enter \
        register_socket_in_synchronous_scope_with_or_without_timers -- --exact --test-threads=1
done
```
