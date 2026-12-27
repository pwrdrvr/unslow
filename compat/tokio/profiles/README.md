# Keeping the same Cargo feature list

When the dependency is named `tokio` the application can keep its
`#[tokio::main]` or `#[tokio::test]` entry point. A current-thread
client that spawns nested tasks and waits for a deadline can use this
manifest entry.

```toml
[dependencies]
tokio = { package = "unslow", git = "https://github.com/pwrdrvr/unslow.git", default-features = false, features = ["rt", "macros", "time"] }
```

```rust
#[tokio::main(flavor = "current_thread")]
async fn main() {
    let answer = tokio::spawn(async {
        let child = tokio::spawn(async { 21 });
        2 * child.await.unwrap()
    });
    let value = tokio::time::timeout(std::time::Duration::from_secs(1), answer)
        .await.unwrap().unwrap();
    assert_eq!(value, 42);
}
```

For a pool select `rt-multi-thread` in place of `rt`. The attribute
`#[tokio::main(worker_threads = 4)]` selects four Unslow owners and
four workers. Set the desired owner count and reserves explicitly with
[Builder](../../../README.md#try-it) to vary them separately.

## What is compiled

| Feature selection | Behavior |
| --- | --- |
| Empty | The dependency-free executor retains its own pooled and current-thread builders. |
| `rt` | Enables the Tokio runtime adapter, including the clock adapter's watch channel and `select!`. The latter require `sync` and `macros`. Networking, timers and the stock multithread runtime remain optional. |
| `rt-multi-thread` | Adds the multithread entry macros and the stock blocking-section support used by the adapter. Ordinary pool tasks run on Unslow. |
| `net`, `time` | Each includes `rt`. The two drivers can be compiled independently. Enable them on the builder or use `enable_all()`. |
| `io-util`, `sync`, `macros` | Each can be used independently with no stock runtime dependency enabled. |
| `fs`, `io-std` | Includes `rt` and supplies a Tokio context for file and standard stream calls even without a network driver. |
| `process`, `signal` | Includes `net` to drive readiness. |
| Original `tokio` option | Combines `rt-multi-thread`, `time`, `net` and `io-util`. |
| `test-util`, `full` | Each keeps its previous behavior, including the original `tokio` option. Add `test-util` to `full` for virtual time. |

The feature list is additive. The [recorded dependency trees](clients.jsonl)
include the exact stock feature names for each build. `rt` uses support
code for the caller adapter even when a plain Tokio runtime could use
fewer crates. Only `rt-multi-thread` and its supersets enable the stock
section guard for `block_in_place`. Use one of those configurations for
mixed-runtime blocking calls. Other dependencies can also enable
features of the shared stock Tokio package. A transitive dependency
using stock `tokio::spawn` keeps its own scheduler. The
[identity controls](../identity.rs) check this boundary directly.

## What ran

Linux x86-64, Rust 1.97.1, Tokio 1.55.0. Every client is its own Cargo
workspace with an identical Rust body between arms. Each request disables
default features. The library's development dependencies cannot silently
supply missing features. The runner reads the normal dependency graph,
checks the registry package versions and checksums against the root lock,
then executes the client with a frozen lock.

| Client check per dependency | Result |
| --- | ---: |
| Programs run, including nested joins, pool entry, timer-only, socket-only, file-only, blocking and utility cases | 13/13 |
| Attribute tests, including paused-clock progress | 2/2 |
| Missing multithread entry rejected with the expected diagnostic | 1/1 |

The [second check](upstream.py) stages the same `50f229db` macro test
files as the [original comparison](../README.md#additional-build-and-streaming-checks).
It changes the Unslow dependency's narrow feature request from `tokio`
to `rt` and `macros`. Both builds then meet **2 of 3** narrow and
**10 of 12** full expectations. The previous Unslow narrow result was
1 of 3. The default pool without multithread support is now rejected.
The `select!` diagnostic still differs in both modes, and the full
type-mismatch snapshot still differs too. These are reported as
mismatches on both sides in [the retained outcomes](snapshots.json).
The check requires agreement with the pinned stock results. Its successful
exit does not mean every diagnostic matched upstream.

These checks are separate from the 1,557 runtime cases and performance
trials. No timings are attributed to a feature change.

## Reproduce

Run from the Unslow repository root with Python 3.11 or newer. The first
two commands need only the saved artifacts.

```sh
d=compat/tokio/profiles
python3 -B "$d/check.py"
python3 -B -m unittest discover -s "$d"
```

For a new build, prepare the verified source folder as described in
[the compatibility runner](../README.md). Use fresh output paths.
The build-only fixtures need the packages from `compat/tokio/fixtures.lock`.

```sh
cargo fetch --locked
d=compat/tokio/profiles
python3 -B "$d/exercise.py" . target/isolated-clients
python3 -B "$d/upstream.py" target/parity/source . target/isolated-macros
python3 -B "$d/check.py" target/isolated-clients/results.jsonl target/isolated-macros/compile.json
```


## Full runtime check and the socket deadline

All 197 test binaries built and all 1,557 names ran in a fresh Linux
check. [Seven placement checks](../identity.rs) also passed. The
[full runtime run](tests.jsonl.gz) passed **1,542** cases, with 12 failed
assertions and 3 process timeouts. Compared by name with
[`af56442`](../../../experiments/rescue/final-tests.jsonl.gz) there was
one additional timeout, the four-worker cooperative version of
`rt_common::yield_defers_until_park`. It reached the 30-second process
limit. We retain the outcome even though the test is intermittent.
All other outcomes match, including the [prior 14 exceptions](../README.md#all-14-differences).

On this host `cargo test --locked` passed 123 checks with no features,
124 each with `rt` and `rt-multi-thread,macros`, 153 with `tokio` and 163
with all features, including 163 in release. Library builds with
`tokio_unstable` passed 20 tests with all features. Clippy passed with
warnings denied on both all-target configurations. With `--features tokio`,
the [linked code counts](assembly.csv) across 29 selected x86-64 bodies
matched the [earlier sample](../../../experiments/rescue/final-asm.csv).
This compares instruction counts and named call sites. Different binaries
can still differ in layout, operands and performance.

In a separate [application study](../accept/README.md), both engines
completed all 393,216 ordinary connections using a bounded socket budget.
The four-worker Unslow pool spent more CPU on async connect. Letting
the caller drive the reactor erased much of that cost. Two earlier
pilot timeouts and the port allocation controls are retained separately.

### The unchanged test

Three workers wait synchronously on a flag. The fourth task connects to a
local listener and joins that operation with an asynchronous accept.
The connect branch reports failure after ten iterations of `yield_now()`
or ten groups of 128 calls to `consume_budget()`. On failure that branch
stays pending. The caller can then start dropping the runtime. If shutdown
cancels the accept branch before it sets the flag, the waiting workers
cannot leave and teardown cannot join them. The saved logs establish
which test started and which process exceeded 30 seconds. They do not
locate the stopping point inside a timed-out process.

The [isolated rerun](exact.jsonl.gz) used the same two Unslow test
executables as their respective full runs and a fresh Tokio control.
Each run starts a new process. Six blocks exhaust all six permutations
of the three executables. The two test names alternate order by block.
The unmodified test includes its own retry logic.

| Unchanged test | Tokio 1.55.0 | Unslow `af56442` | With Cargo changes |
| --- | ---: | ---: | ---: |
| Explicit yield | 36 passed | 35 passed, 1 timeout | 36 passed |
| Cooperative yield | 36 passed | 36 passed | 35 passed, 1 timeout |

Both Unslow builds can time out in this family. There is insufficient
evidence to attribute the extra full-suite timeout to the Cargo changes.

### Observing after the cutoff

The [diagnostic](readiness.py) extracts the builder and inner attempt
only from the exact verified input. The new observer runs on the caller
**after** the original oneshot reports failure. It keeps the runtime
alive for up to 250 ms, checking the flag approximately every 100 µs.
A forced release would count as censored. There were none. The 216 new
processes performed 64 attempts each. These are individual attempts,
distinct from the retrying test passes above.

| Mode and build | No failure sent | Flag already set at the first check after failure | Flag observed later |
| --- | ---: | ---: | ---: |
| Explicit, Tokio | 2,304 | 0 | 0 |
| Explicit, prior | 2,116 | 6 | 182 |
| Explicit, Cargo changes | 2,113 | 7 | 184 |
| Cooperative, Tokio | 2,304 | 0 | 0 |
| Cooperative, prior | 2,300 | 0 | 4 |
| Cooperative, Cargo changes | 2,299 | 0 | 5 |

The longest [post-failure observation](after.jsonl.gz) took 1.25 ms
or less. This includes wakeup and sampling delay. The original process
timeouts remain unresolved individually. A pool worker on Unslow can
yield to its own queue repeatedly while the dedicated I/O driver has
yet to report readiness. An application waiting for a connection should
await the socket, with a time-based deadline if needed. A yield count
does not guarantee a driver turn.

### Verifying the observations

The replay checks all test names, orders, arm identities, per-attempt
counts and delays, including the two full-run binary hashes for the
isolated unchanged tests.

```sh
d=compat/tokio/profiles
python3 -B "$d/replay_readiness.py"
```

To repeat on Linux, build from the same [verified source](../README.md#how-to-replay).
For the new comparison the commands below assume the current checkout
contains the Cargo changes. Use a fresh destination for each command.
Freshly linked binaries can have different hashes. The archived hashes
refer to the original executables.

```sh
mkdir -p target/prior
git archive af564420bda4599733a58326b24287c29e12b94d Cargo.toml Cargo.lock src examples | tar xf - -C target/prior
d=compat/tokio/profiles
python3 -B "$d/readiness.py" exact target/parity/source target/prior . target/recheck
python3 -B "$d/readiness.py" after target/parity/source target/prior . target/observed
python3 -B "$d/replay_readiness.py" --after target/observed/results.jsonl
```
