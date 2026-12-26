# Regression inventory

The two labs used different names for related problems. This table ties each
failure to an executable case. The case names can be selected with
`python3 run.py --plan --select …`. A wildcard needs quotes in the shell.
The source and the independent count oracles live in [workloads.py](workloads.py).

## Where these checks came from

* Tokio scheduler diagnostics at `d27cae0c7102d98a29b7b6ce08a1a823172ad7d6`,
  branch `perf/mt-regression-suite`. The probe, deadline helpers, backlog
  and HTTP bodies come from `benches/examples/scheduler_{probe,backlog,service}.rs`
  and `benches/examples/scheduler_deadlines/probes.rs`. The count checks,
  case sizes and checkout guard come from `benches/scheduler/{matrix,leases,service,checkout}.py`.
  The newer local handle, join and tick experiments supplied additional designs.
  The remote load follows `benches/rt_multi_threaded.rs`.
  See the [Tokio license](licenses/TOKIO-MIT).
* Rayon scheduler lab at `3b56e8095ac1af308255cc41beb5a511385b3d1c`,
  branch `research/benchmarks`. Arithmetic, shapes, scopes and tick regions
  come from `ci/scheduler/src/{main,cases,tick}.rs`. Case sizes come from
  `ci/scheduler/run.py`, and queue ordering follows `examples/queue_wait.rs`.
  See the [Rayon license](licenses/RAYON-MIT). Both lab revisions are research
  snapshots. Running this crate does not require access to those Git branches.
* The [kernel history](history/rayon-m2.csv) is the uninstrumented stock subset
  of `ci/scheduler/results/churn/kernel.csv` at that revision. SHA-256 of the
  input is `40127292c247b40ebae814638d6fe1d85fdd382ff78b421ac73dd94e90bf85bd`.
  The original stock Rayon revision was `599425d4a4c64714632817f48496dbc53f656a90`.
  CPU fields are per-operation microseconds. Mach, Unix and switch entries
  are calls or switches per operation. The three single-thread controls ran
  200,000 operations apiece. The other rows used 12 workers and eight
  process windows on M2 Max. These are historical reference values only.

## Why keep the uncomfortable cases

* **Fast tiny tasks, slow rescues.** The old Tokio whole-queue 8 µs test
  at four workers saved 30.4% CPU on tiny followers. Its alternating wall
  time rose 50.5% and stalled p99 rose 35.9% in 12 confirmation pairs
  (`benches/scheduler/m2-leases.md`). Keep all three rows together.
* **Cheaper bursts, slower dependent work.** The old Rayon experiment
  in `ci/scheduler/CHURN.md` saved 22.8% CPU on bursts at 12 workers.
  The 2,048-spawn chain took 8.4% longer across the same 12 paired blocks.
  A separate shorter-search experiment in `DUAL.md` saved 64% CPU on
  Linux tiny dispatch and increased early-exit mean time by 125%.
* **Kernel entries can return to the same thread.** The original single-thread
  yield control counted 200,000 Mach calls and 175 switches. System CPU,
  thread switches, worker transfers and cooperative yields measure different
  things. High system time gives a reason to trace a workload. A counter
  alone cannot identify which specific calls consumed it.

## Tokio

| Selection | Failure it can expose | Measured unit or check |
| --- | --- | --- |
| `probe/ping`, `chain`, `lanes` | Waking on a different owner, starved connections | One or four capacity-one relays, eight independent pairs. Per-trip time and requester changes |
| `probe/local`, `remote`, `four`, `tiny`, `overflow` | Paying for helpers on short work, loss on queue spill | Child timestamp from wave start, widths 64, 4, 1 to 8 or 1,024 |
| `probe/yield`, `selfwake`, `mutex` | Unfair requeueing | Eight yields or direct wakes, plus yielding under a shared lock |
| `probe/cpu`, `mixed`, `tree`, `cancel` | Serializing heavy siblings or losing a cancellation | Short and heavy tails, binary tree assertions or 32 aborted tasks fully drained |
| `probe/single`, `double`, `phase` | One runnable receiver stranded after a send | 200 µs hold, optional sibling, or a slow send every 127 turns |
| `probe/uds`, `tcp`, `paced`, `inject` | Driver starvation while tasks self-sustain | 32 echoes per wave, or independent deadline clocks for submissions, I/O and timers |
| `probe/timer`, `refresh`, `renew`, `frames`, `earlier`, `tighten`, `watchdog` | Excess timer work and missed earlier deadlines | Common deadlines, 64 resets per batch, monotonic, live and channel-fed variants |
| `probe/dispatch`, `idle`, `burst` | Unnecessary wakeups and slow starts after idle | Single arrivals or 1/8/64/256 after gaps. Idle uses requested milliseconds |
| `probe/blocking`, `inline`, `handoff` | Confusing blocking-pool handoff with automatic rescue | Eight sleeps on the blocking pool, eight direct worker sleeps or stock-only block_in_place |
| `backlog/*` | Losing a singleton, alternating or consecutive heavy jobs, synchronized stalls | 128 followers or 10,000 on overflow. Validate every ID once, record first poll, completion, starts before and during stall |
| `churn/{one,wide,forest,set,race,yield}` | Dropped joins, unfair first winner, slow cancellation drain | One or twelve producers, width 64 or 63-node tree. First result and full drain kept separate |
| `churn/{current,shared,mailbox,deadline,stream,timed-stream}` | Extra shared references and timeout cost | Twelve concurrent lanes of 64 operations. Handle clones are consumed with black_box. Every message is checked |
| `remote/*` | Publication under continuously yielding or spawning workers | Fixed foreground arrivals with counted, variable background work. Separate 1,000-node chain and 10,000-job local and external controls |
| `ticks/*` | Serial work inside vs outside the worker | Eight four-job regions per tick, 17 sequential oracles. Count expired and skipped slots against the original 1 kHz clock |
| `http/*` | Tail loss, lost requests or disguised client cost | Two processes, fixed rate, verified persistent HTTP/1.1. Pulse-free stock client. Pipeline, echo, downstream, relay, fork, mixed, 64-child fan-in, skew, sliced and first-winner cases |

In the table, braces abbreviate choices. Select individual names or shell-style
wildcards. `probe/chain` is a channel relay. `remote/chain` is a sequence
of dependent spawns. Neither is identical to the nested client chain in
[the original Unslow benchmark](../examples/shared/work.rs).

## Rayon and shared controls

| Selection | Failure it can expose | Measured unit or check |
| --- | --- | --- |
| `rayon/{balanced,deep,wide,skewtree,dfs}` | Excess exposure or stalled parallelism | 8,192 nodes. Bounded DFS keeps a split budget of eight |
| `rayon/{empty,one,four,sixteen,fifo4,fifo16}` | Per-scope and FIFO overhead | 128 scopes per operation with the indicated job count |
| `rayon/{chain,nested,reopen,mixed,fifo-tree,injected}` | Dependent joins, wake loss after re-entry or external submission | 2,048 spawns in chain. Reopen work scales with worker count |
| `rayon/{tiny,medium,hot,cold,burst,short-request,find-middle}` | Hidden cost on short calls and early exits | Tiny recursive joins, 2,048-element iterators, serial gaps, fixed request or find_any. A hit can change work executed |
| `rayon/{uniform,skew,split,heavy-tail,striped,sort}` | Locality traps on uneven CPU loads | Fixed mix functions and fixed arrays, including late and distributed heavy work |
| `rayon/{scan-eager,scan-cap,recursive-medium,tick-inside,tick-outside}` | Counter overhead, poor scan splitting, scheduler churn | 8,192 nodes or eight measured parallel regions separated by serial work |
| `fair/*` | A long head-of-line job hiding the wait of short jobs | Same six long and six short jobs on all runtimes. Fixed independent order or seeded shuffle. Short wait and both response distributions |
| `bridge/*` | CPU-pool placement and async overhead confounded | Eight bounded streams, one outstanding request each. Hold Rayon jobs and total Rayon workers fixed. Bimodal isolates seven short streams from a heavy neighbour |
| `control/*` | Attributing every kernel entry to a context switch | Single-thread no-op, native yield and getrusage loops |

The direct Rayon fixtures preserve the source bodies and their assertions.
Some scope-only jobs consume results with black_box and return a zero sentinel.
A repeated sentinel cannot detect a missing side effect. Keep the separate
exact-once and borrowed-data tests. The bridge, fixed-width fairness test,
loss accounting, windows, runtime setup, sampling and reporting differ from
the upstream research runners. Historical thresholds need fresh paired runs.

## Boundaries

This panel does not replay every application checkout, the entire rayon-demo
inventory, real network loss, hardware counters or a complete compiler build.
It does not claim equivalence for a library compiled against its own Tokio,
or for a Rayon closure that waits for a sibling on one worker. Application
loads and native runtime accounting still need their own checks before a
change becomes a default.

## Progress under contention

Run `cargo test --locked --test progress -- --test-threads=4` separately
from timing work. [progress.rs](tests/progress.rs) compiles the same files
under a stock Tokio import and under `use unslow as tokio`. On 64-bit Unix
each runtime has 13 checks. The worker counts here are physical counts.
There are no extra reserves and no I/O batching. A task may deliberately
block a worker. A timeout or stalled test is a failure, never a timing sample.

The source is Tokio's `perf/mt-regression-suite` at
`dea7a470b6100c07876984025c73c57508486009`, under the
[Tokio license](licenses/TOKIO-MIT). The tests retain the original loop
counts, deadlines and public completion assertions. The cancellation test
also checks each job's drop count individually.

| Upstream file under `tokio/tests/` | What the consumer must observe |
| --- | --- |
| [rt_backlog.rs](tests/progress/backlog.rs) | A peer drains 128 unique IDs while the parent blocks. A single queued child and yielding siblings reach peers. All 4,096 cancellation guards drop once. |
| [rt_last_searcher.rs](tests/progress/last_searcher.rs) | Timers, a Unix socket, external submissions and local children progress with one worker blocked. A burst can occupy every worker. |
| [rt_earlier_timer.rs](tests/progress/earlier_timer.rs) | After cancelling later registrations a timer moved forward still fires, with time alone and with time plus I/O. |
| [rt_threaded.rs](tests/progress/threaded.rs) | A self-woken parent can release a blocked child at zero and 256 preceding spawns. Local and foreign wakes return a task to its original single-worker pool. |
| [rt_metrics.rs](tests/progress/metrics.rs) | A live-task count follows four waves of registration, cancellation and completion and reaches zero after shutdown. |

The original test names describe Tokio internals. The assertions do not
require either scheduler to implement a LIFO slot, a searcher, or the same
queue capacity. Detached handles are dropped explicitly. Internal unstable
overflow and cumulative spawn counters are omitted. The live gauge is read
through a cloned handle each time because Unslow returns a snapshot. The
tests exercise observed schedules and cannot prove progress on all schedules.
