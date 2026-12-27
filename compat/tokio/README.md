# Running Tokio programs on Unslow

**The original run passed 1,543 of 1,557 unchanged test cases** with the application
dependency named `tokio` pointing to Unslow. The same cases all passed on
crates.io Tokio 1.55.0. Twelve assertions failed and two cases timed out
on Unslow. Every discovered case started. This is evidence for switching
many applications by changing their manifest, with real exceptions.

The [Cargo feature check](profiles/README.md) repeated all 197 programs.
It passed **1,542 of 1,557**, with the same 14 exceptions plus one
timeout in the four-worker cooperative yield and socket test. All seven
placement checks passed. In separate repeated launches this family also
timed out on the earlier release. A diagnostic kept the listener alive
after the test's ten-yield cutoff. It observed every accept flag, including
those that arrived late. The original coverage table below remains pinned.

At `bf21eb7`, after changing external placement and peer recovery, we
reran all 197 test programs on Unslow on Linux x86-64 with Rust 1.97.1.
All seven runtime identity checks passed. Each named test had the same
outcome as in the original comparison, including the same 14 exceptions.
The stock records come from the original run. To compare the
[new records](results/peer-admission.jsonl.gz) by target and test name, run
`python3 -B compat/tokio/turns.py check-tests --data compat/tokio/results/peer-admission.jsonl.gz`
from the repository root.

The [reply-order study](REPLIES.md) repeats these checks at `28f3003`,
with identical results by name. It measures unchanged senders separately
from senders that yield before doing a long calculation.

The [stall rescue change](../../experiments/rescue/README.md) at
`af56442` also passed all seven identity checks. All 1,557 named outcomes
in the [replay](../../experiments/rescue/final-tests.jsonl.gz) matched the
earlier Unslow runs. Run `python3 -B experiments/rescue/verify.py` to
check these records alongside the progress measurements.

At `454db4c`, with [live counters](counts/README.md) and
[coordinator parking](../../experiments/coordinator/README.md) together,
the seven identity controls passed and all 1,557 outcomes again matched
individually. The [combined record](../../experiments/coordinator/combined.jsonl.gz)
includes the two timeouts and 12 failed assertions.

At `26ab6fb`, the [caller wake change](../../experiments/one-owner/README.md)
passed all seven identity checks. All 197 test programs ran again. Their
[named outcomes](../../experiments/one-owner/combined.jsonl.gz) matched
the [preceding build](../../experiments/roots/combined.jsonl.gz). Both
records keep the original 14 exceptions. Use
`python3 -B experiments/one-owner/replay.py` to verify the comparison.

The [fixed input inventory](sources.sha256) covers 401 files from
`perf/mt-regression-suite` at `50f229db936b630c423c5fb2b7facf7d5772fe31`.
It includes the full set of top-level scheduler clients and integration
test sources at that commit. Use a checkout containing the Git objects
to stage them. Their Rust bodies stay byte-identical. The generated
workspace replaces the package manifests and uses [one lock](Cargo.lock).
The source branch's own Tokio manifest says 1.54.2. The **control
dependency** here is the published 1.55.0. The third-party dependencies
use the original Tokio in both builds.

These Linux x86-64 results used Rust 1.97.1 with Unslow
[d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878).
The executor's own [CPU, throughput and latency study](../../evidence/compatibility/README.md)
uses a different benchmark. The [Tokio and Rayon lab](../../regression/README.md)
compares adapted workloads and is independently versioned.

The [full performance comparison](PERFORMANCE.md) checks all 32 scheduler
cases, seven Criterion measurements and eight HTTP workloads with the
original scoring scripts. It finds substantial gains as well as
confirmed regressions. See the [complete tables](TABLES.md).
The [repeat at af56442](dec27/PERFORMANCE.md) retains the same application
sources and identical stock binaries. It checks which gains and losses
recur and how many workers actually participated.
For one-owner services, a [separate configuration study](DRIVER.md)
keeps the same request code and changes where the reactor runs.
The [live task count study](counts/README.md) compares the unchanged
`scheduler_counts` application with active sampling during nested joins.

The [cooperative budget experiment](credits/README.md) tests six Unslow
builds. Batching worker turns cut CPU on several workloads but one
variant added 165% to median frame latency. The changes remain experimental.

The [socket readiness study](readiness/README.md) follows each wake while a
worker submits 24 CPU jobs. Protecting the first outside wake helped a
single reader but could delay a second one behind 1,023 siblings. A separate
placement test moved just the one-byte read to the existing Tokio driver.

## Compiled, executed and passed

| Work | Crates.io Tokio | Unslow |
| --- | --- | --- |
| Test targets linked | 197/197 | 197/197 |
| Test programs with runnable cases | 164 | 164 |
| `tokio/tests` cases | 1,543/1,543 | 1,529/1,543 |
| `tests-integration` cases | 14/14 | 14/14 |
| Scheduler example programs linked and run | 12/12 | 12/12 |
| Checked example configurations | 77/77 | 77/77 |
| Criterion programs linked and exercised in test mode | 18/18 | 18/18 |
| Named Criterion functions exercised | 97/97 | 97/97 |
| Application and stress examples linked | 21/21 | 19/21 |
| Unix example checks passed | 18/18 | 16/18 |
| Integration helper binaries run successfully | 3/3 | 3/3 |

[Target counts](results/coverage.csv) · [test cases](results/tests.jsonl.gz) ·
[link records](results/links.jsonl.gz) · [scheduler runs](results/smoke.jsonl.gz) ·
[application checks](results/applications.jsonl.gz)

The test targets comprise 192 Tokio files and five additional integration
files. Thirty-three list no tests with these build and platform settings.
They only receive compilation credit. Three named-pipe examples compile
platform stubs on Linux. We exclude them from the executed count. An
application check can be a request and verified reply followed by stopping
a long-running server. [The peer implementation](applications.py) gives
the contract for each. Criterion test mode checks execution, without a
performance claim.

This inventory does not cover every test in Tokio's repository. The
Tokio implementation's private queue and scheduler unit tests, Loom
models, platform-only behavior, Miri and a complete feature powerset
are outside the direct substitution check. The remote timer shutdown
fixture requires an instrumented Tokio implementation. The ordering
fixture emits assembly only. The external router requires its own
application. A test of a transitive library alone does not establish
placement of an application's tasks.

## Where the work runs

Rename the dependency in Cargo, keeping imports and attribute macros
unchanged. The [root setup](../../README.md#try-it) gives a runnable
example. The [seven identity controls](identity.rs) are additional to
the 1,557. They all passed, checking runtime IDs, worker IDs, nested
spawns, live counts, caller threads and an independently named stock
dependency.

| Path | What the controls verify |
| --- | --- |
| `#[tokio::main]`, `#[tokio::test]` | The macros build through the alias in both pool and current-thread modes. Nested ordinary jobs have distinct Unslow task IDs. |
| `Runtime::new` and `Builder::new_multi_thread` | The root runs on the caller. Spawned jobs run on Unslow workers. |
| `Builder::new_current_thread` | The caller driving the queue runs spawned jobs as logical worker zero. A stock Tokio adapter provides reactor turns. Stock task IDs inside those jobs can be the adapter's shared ID. |
| `Handle::current` and nested `enter` | Each guard changes and restores both contexts. Entry sets a submission target and does not move the current poll. |
| Stock dependency `spawn` | The task stays on Tokio. Aliased application spawns from that task can return to Unslow. |
| `spawn_local`, `LocalSet`, `LocalRuntime` | Tokio drives local futures on the caller. Ordinary aliased spawns still enter Unslow queues. |
| `spawn_blocking` | A stock blocking thread enters the originating Unslow context. Started closures are non-preemptible. |
| Sockets, timers, channels, file and process APIs | Unslow delegates these to Tokio. The scheduler change concerns how application futures are placed and polled. |

## All 14 differences

The runs used `--cfg tokio_unstable`. No timeout or failed assertion
was replaced by a successful retry. After an interrupted test process
the harness starts a new process for the cases that never began. An
independent prior run with a longer timeout found the same 14 differences.

| File and count | Observation |
| --- | --- |
| `join_handle_panic`, 4 | The tests expect a panic from foreign waker callbacks to escape. Unslow isolates callback panics, including wake followed by a separately panicking destructor. A faulty waiter can still lose its notification. |
| `rt_threaded`, 1 | `requeued_parent_progresses_while_lifo_child_blocks` reached its overflow assertion after progress. A focused diagnostic at `rt_threaded.rs:1133:13` observed zero and expected one for 256 fillers. Unslow has no spill from a bounded Tokio queue. |
| `rt_threaded`, 2 timeouts | `parked_worker_checks_injected_queue_after_failed_search` coordinates an idle worker search. Unslow does not run that search. `test_tuning` waits for Tokio's dynamically tuned check interval to exceed the fixed fairness bound used here. |
| `rt_unstable_eager_driver_handoff`, 1 | `deadlocks_consistently` expects a timeout. Unslow's independent driver completed the operation. The positive progress case passed. |
| `rt_unstable_metrics`, 5 | `worker_steal_count` and `worker_overflow_count` assume different scheduling operations. `worker_noop_count` observes different parks. `worker_thread_id_threaded` expects a physical worker to change identity while lending progress. `worker_poll_count_and_time` expects the caller mean to be zero where Unslow reports elapsed busy time per dequeue. |
| `task_blocking`, 1 | `useful_panic_message_when_dropping_rt_in_rt` expects a nested runtime drop to panic. Unslow permits the drop. |

[Separate owner progress tests](../../tests/owner_progress.rs) cover a held
park callback, the parent and child with 0 and 256 fillers, and external
admission during continuous fast and slow chains. They passed 50 repeated
release runs. They do not replace any rows above. A [prior failure](results/signal-before.json)
in the Criterion signal client exposed a caller reactor turn before all
listeners were registered. It passed 50 consecutive runs after the
listener scheduling fix and is included in the final smoke results.

The unchanged `custom-executor` example passes a concrete Tokio handle
into `tokio_util::context::TokioContext`. Unslow's handle has a different
type. In a separate build, importing `RuntimeExt` and using `rt.wrap(f)`
lets the foreign executor bind its socket with either dependency.

The unstable `dump` example lacked task backtraces in that build. The
[new opt-in diagnostics](dump/README.md) ran it unchanged in ten signal
tests. Nine of eleven additional dump tests passed. The other two require
a literal Tokio symbol name. These are separate from the frozen totals.

A supplemental `wheel_owner` fixture failed the foreign-scheduler case
on **both** engines in the alternative timer path. A foreign poll can
have a different physical worker and entered timer owner. That fixture
is outside the 197 files and remains a separate limitation.

## Additional build and streaming checks

Two more sets of pinned clients have their own [locked dependencies](fixtures.lock)
and [results](results/fixtures.json). They are outside the 1,557 runtime
cases and the scored performance gate.

| Check | Tokio | Unslow |
| --- | ---: | ---: |
| Full macro pass and compile-fail expectations | 10/12 | 10/12 |
| Narrow runtime macro expectations, including two repeated cases | 2/3 | 1/3 |
| Macro Clippy command and corresponding runtime test | Both passed | Both passed |
| Axum SSE reader tests | 2/2 | 2/2 |
| Streaming server configurations | 4/4 | 4/4 |

Both arms compiled all six positive full-feature clients. Both rejected
all six invalid inputs. Two diagnostic snapshots disagreed with the
pinned text. The invalid `select!` diagnostic refers to a registry path
instead of a workspace path. The type mismatch reports the async block
with a longer file path and source span. The snapshots still count as
failures. The narrow configuration repeats the `select!` discrepancy.
It also tests that `#[tokio::main]` rejects the default multi-thread
flavor when the user enabled only `rt` and macros. The original harness
used `tokio` on Unslow, enabling multi-thread support. That example
compiled, which failed the negative test. In the
[new narrow build](profiles/README.md), Unslow also accepts `rt,macros`
and rejects the missing multi-thread runtime. Both engines now meet 2/3
narrow expectations. The saved 1/3 above records the original run.

The published Tokio client drove both Axum servers with and without
heartbeats, at one and twelve workers. Each configuration checked 4,096
events on each of twelve streams, 393,216 events across eight processes
per role. The client checked event content and sequence, with timing
samples retained for each group of 256. The application spawns its
server through the chosen dependency. Axum's internal connection tasks
still use its own Tokio dependency. This checks interoperability without
attributing all handler work to Unslow.

## Scheduler reporting tools

The pinned source also includes the scheduler's Python test modules.
On macOS with Python 3.15.2, **116 of 117** checks passed across 21
modules. The remaining case, `test_submission_blocks.Submissions.test_work_and_width`,
supplies 360,000 samples for 360,000 waves. The remote workload
requires 64 samples per wave, or 23,040,000. The validator rejects
the fixture with `ValueError: invalid or mismatched work`. We kept the
test unchanged. The [case list](results/tooling.json) records the error.
These checks exercise the measurement tools independently of either
runtime. They carry no Rust compatibility or performance credit.

## How to replay

The checked-in records require Python 3.11 or newer. From the repository
root, run the following without a compiler or external source tree.

```sh
python3 -B -m unittest discover -s compat/tokio
cd compat/tokio
python3 -B report.py --frozen results/{tests,links,smoke,applications}.jsonl.gz | diff -u results/coverage.csv -
python3 -B deadlines.py results/edits.jsonl.gz results/variants.json | diff -u results/deadlines.csv -
```

For a fresh run, use a disposable Linux environment with a trusted local
copy of the indicated branch and enough disk for the release binaries.
The clients open sockets, launch processes, write files and send signals.
Use new output directories. With `--git` the staging tool reads the pinned
objects even if the checkout has other changes. Without it every listed
working file must match. Run from the Unslow root.

```sh
u=compat/tokio
tree=target/parity
python3 -B "$u/stage.py" --git "$TOKIO_REPO" "$tree"
python3 -B "$u/tooling.py" "$tree/source" --verify
python3 -B "$u/audit.py" "$tree" target/audit --timeout 30
(cd "$tree" && RUSTFLAGS="--cfg tokio_unstable" cargo test --locked -p parity-owner --test unslow_identity -- --test-threads=1)
python3 -B "$u/link.py" "$tree" target/links
python3 -B "$u/smoke.py" "$tree" target/links target/smoke.jsonl
python3 -B "$u/applications.py" target/links target/apps.jsonl
python3 -B "$u/report.py" --frozen target/audit/cases.jsonl target/links/links.jsonl target/smoke.jsonl target/apps.jsonl
python3 -B "$u/fixtures.py" "$tree/source" target/fixtures
```

The `tooling.py` command runs only hash-verified Python modules in a fresh
temporary directory. Its `--verify` mode accepts a replay only if the
names, statuses and final diagnostic match the saved result. The test
runner still prints the error. Without `--verify` the command emits a
fresh JSON record and returns nonzero for the known failure.

At the recorded revision `audit.py` and `link.py` each exit 1. Review the
saved failures, then continue with the next command. A build or inventory
error can also exit nonzero. The last command rejects missing targets,
mismatched names or a reduced argument set, even if both arms omit the
same case. Omit `--frozen` to inspect a different enabled test inventory.
The additional fixture command also exits 1 on the retained compile-time
expectation failures. It writes `fixtures.json` and the individual logs
before returning that result.
The raw test logs remain in the audit directory. The portable ledger
contains outcomes, per-process durations, exit statuses and digests.

The initial [one-percent probe screen](results/screen.jsonl.gz) and
[first pair of focused cases](results/focus.jsonl.gz) are short runner
checks. The [complete series](PERFORMANCE.md) uses full counts and
includes that first pair of focused runs. All use the same linked probe
binaries as the functional tests.

```sh
python3 -B compat/tokio/compare.py target/parity target/links target/screen.jsonl --scale .01
python3 -B compat/tokio/compare.py target/parity target/links target/focus.jsonl --cases dispatch four
```

See [the two deadline application changes](DEADLINES.md) for the
alternative implementation and its separate performance measurements.
