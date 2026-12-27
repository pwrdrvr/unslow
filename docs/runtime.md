# How Unslow schedules futures

An owner is a queue. Its driver is the worker allowed to take the next task
from that queue. Every worker has one fixed owner. A reserve worker parks
until it is designated the new driver. Workers never search for work.
A worker that just completed an invited batch can ask the named source
for the next pair from that same batch before parking.

## Pool provisioning

Let `B` be `cpu_budget` and `W` be the physical worker count.
The default `B` is the process's available parallelism. Setting just
`worker_threads(n)` chooses `B = W = n`. Otherwise `W` defaults to `4 × B`.
`threads_per_cpu(f)` overrides an earlier explicit worker count.

`owners = min(B, ceil(W × busy_target / 100))`. Omitting the percentage
uses the full budget if enough workers exist. Remainders are distributed
by worker ID modulo the number of owners.

| Example | Budget | Workers | Busy target | Drivers | Parked reserves |
| --- | ---: | ---: | ---: | ---: | ---: |
| `worker_threads(4)` | 4 | 4 | default | 4 | 0 |
| `cpu_budget(4).threads_per_cpu(1)` | 4 | 4 | 100% | 4 | 0 |
| `cpu_budget(4).threads_per_cpu(4).busy_target(25)` | 4 | 16 | 25% | 4 | 12 |
| `cpu_budget(4).worker_threads(10).busy_target(25)` | 4 | 10 | 25% | 3 | 7 |

For four owners, a fifth worker backs only owner 0. Workers 5, 6 and
7 then back owners 1, 2 and 3. Each complete group of four adds one
reserve **per owner**. Eight workers can cover one held poll on every
owner locally, while sixteen can cover three. Once a lane runs out of
local reserves, progress may require moving the queued task to another
owner. The [reserve tests](../tests/reserve_layout.rs) record each
child's physical worker while its ancestors are still blocked.

Choose extra workers for the number and distribution of simultaneous
stalls. A program with one hot lane can exhaust its local capacity while
reserves on other lanes remain parked. For planned blocking work, use
the blocking pool or an [explicit blocking section](#explicit-synchronous-sections).

This sets normal concurrency. It neither pins workers nor imposes an OS CPU
quota. A still-running poll and its replacement may overlap. Account for the
caller, one coordinator for pools larger than one worker, the optional Tokio
driver thread and any blocking work separately. Compare CPU per useful job
as well as wall time. See [measurements](../evidence/README.md).

### Caller-driven runtimes

`Builder::new_current_thread()` creates one logical owner and no scheduler
threads. `Runtime::block_on` drives that queue. The root can borrow local
state and runs on the caller. A queued task sees `worker_id() == Some(0)`.
Concurrent callers can drive their own roots, but just one at a time can
run queued tasks. Returning or unwinding relinquishes that right. Outside
`Runtime::block_on` calls the queue can retain ready work indefinitely.
Calling `Handle::block_on` alone only polls its root.

With feature `rt` (included by `tokio`), the caller normally drives a
Tokio current-thread reactor.
One internal Tokio future polls Unslow jobs from the same owner queue.
The queue publishes its idle waker under the queue lock, then signals it
after unlocking. While this waker is registered it is the only wake path
needed for that lane. Tokio controls reactor turns, caller handoff and
virtual time. A busy child can still delay another task or a timer. Use
`separate_driver(true)` with enabled I/O or time to run the reactor on its
own thread if independent progress matters. A paused clock requires the
caller-driven reactor and the `test-util` feature.

Without `rt`, or with a separate driver, the native caller loop uses
one condition variable for the queue. Each caller marks its own root
as about to sleep under the queue lock. An earlier wake sets readiness
and prevents the wait. A later wake locks the queue and broadcasts to
possible waiters, since only one of them can poll that root. A local
join on a running caller just records readiness. The
[wake study](../experiments/one-owner/README.md) checks early, concurrent
and stale notifications, plus the cost of four unrelated sleeping roots.

Each adapter poll dispatches at most one Unslow task. When a child wakes
itself, it returns to the FIFO. If no other work is ready, the adapter
yields to Tokio immediately. Otherwise it allows up to one more dispatch
per job already ready before explicitly yielding. New work cannot extend
that limit. The hot slot can still change the order, and Tokio can check
I/O sooner under its normal event interval. See the [caller reactor
measurements](../compat/tokio/TURNS.md).

## From admission to completion

1. External roots start round-robin. Outside any entered runtime, a producer
   checks whether its previous inbox still has pending work. If the latest
   observation and at least eight of the last 32 are positive, the producer
   can reuse that owner. The group cap starts at two. Every 16 submissions
   it grows with the number issued per owner, up to the smaller of 32 and
   the overload threshold. A sampling interval of at least the queue delay
   (default 500 µs) clears the history. A synchronous `enter()` keeps
   round-robin placement. In `Runtime::block_on` or `Handle::block_on`,
   a pool caller issuing at least the overload threshold of submissions
   in a single poll switches to groups of up to the smaller of 32 and
   the threshold, also for the next poll. Set
   [`block_on_batching(false)`](../experiments/roots/README.md) to
   continue cycling among owners even during a burst. This leaves the
   threshold for splitting queues unchanged.
   Each task is published immediately. The owner swaps its empty buffer
   with the incoming batch under a short mutex and drains it privately.
   An unbounded self-waker cannot crowd out external work. The driver
   checks for pending arrivals at least every 16 dequeues, at forced FIFO
   turns and before parking.
2. A nested spawn takes the current owner's queue mutex and places the
   child in its hot slot. An older hot entry goes to the FIFO tail. A
   wake after suspension normally uses the most recent poll owner. The
   reciprocal wake rule below can change the next placement. A worker takes
   at most three consecutive hot entries when FIFO work is waiting. Spawning
   never polls the child synchronously.
3. The worker releases the lock before polling. A wake during a poll sets a
   bit. On `Pending` the worker can recycle its existing reference as a FIFO
   entry under the lock for the next dequeue. Concurrent wakes coalesce.
   `yield_now()` uses this path. It does not invoke the OS thread yield API.
   At the three-turn limit, if the FIFO is empty, the worker first moves
   the waiting hot task to the FIFO ahead of the yielding task. For example,
   a sender can notify its only receiver and yield before a long calculation.
   An existing FIFO entry keeps its turn. This local ordering rule does not
   guarantee which task runs next across workers or preempt a running poll.
4. A task that suspends without a wake gets a slot in its original owner's
   registry. This keeps even a detached task alive if it saves no waker.
   A ready leaf needs no slot. Moving work changes the next poll owner,
   leaving the pinned allocation and the registry entry in place.
5. A worker arms the inbox under the producer's mutex and waits on a
   condition variable under the queue mutex. A producer drops the inbox
   mutex before taking the queue mutex to signal. Idle workers have no
   timeout. The coordinator also waits indefinitely once the pool is idle.
   During an active sampling interval new bursts do not restart the timer.

## Occupied workers with empty queues

A blocked poll with no queued work cannot benefit from a transfer.
The coordinator can stop periodic scans when every active owner has
stayed in the same poll for eight times the stall threshold (4 ms by
default), with no runnable tasks or pending offers. Short gaps keep the
ordinary sampling interval.

Before sleeping it holds the wait mutex, tries the queue and inbox locks
without waiting, and rechecks the observation. A changed turn, contended
lock or new work keeps the timer running. On each active owner it arms
both the inbox notification and a flag on the queue. The next publication
wakes a sleeping coordinator for an immediate check. If the driver drains
the inbox before the producer can signal, the drain also checks the flag.
An idle owner becoming active starts the ordinary timer.

This changes when to look at existing evidence. The stall threshold,
transfer rules and reserve limits still apply. See the
[idle, blocked and late-arrival controls](../experiments/coordinator/README.md).

## When work moves

A reserve can take over a whole queue, or an owner can transfer a bounded
batch to a different owner. Only stall rescue can send a batch to a busy
recipient. The sender of a wake has a separate option on its own empty queue.

| Evidence | Default | Action |
| --- | --- | --- |
| Queue pressure | At least 32 ready | Send half the queue, up to 256 oldest FIFO entries, to an idle owner. |
| Ready age | At least 500 µs and two ready | Apply the same split. Age uses two observed epoch changes separated by the configured delay. |
| One poll fills an empty queue | At least 32 new siblings by default, plus a service sample | Keep cheap work local, send ordinary blocks or invite up to seven idle owners to share a costly group. |
| Sustained burst inside a poll | At least 128 ready and at least the configured pressure threshold | At multiples of 32, try an advertised idle owner. A fresh producer can defer this choice up to one block per participant, then offer several blocks at once. |
| Unchanged poll with ready work behind it | At least 500 µs since observation | Prefer an idle reserve of the same owner. Otherwise try an idle owner, an unused reserve on another stalled queue, or a progressing owner. Include the hot slot and allow even a singleton to escape. |
| Displaced peer waking a parked sender | At least eight reciprocal replies, at least 500 µs total waiting for dispatch and an expired lease | Place the peer on the sender's otherwise empty queue when the sender next wakes it. |

Peer recovery matches both task IDs, the peer's current owner and the
sender's last transfer. A qualifying reply starts a busy interval and the
first poll must wake the same displaced peer. The sender tries only its own
queue, with no waiting for a lock. The previous owner handles the wake if
that attempt fails. `peer_moves` counts completed changes at dequeue and
is included in `delay_moves`. Recovery leaves the stall cooldown unchanged.
If the sender switches to a synchronous wait, it can need another rescue.
Set `Builder::peer_recovery(false)` to disable this behavior.

The coordinator samples at 250 µs while active. It tries queue locks without
waiting for slow owners. It rechecks the move conditions under both locks.
A one millisecond lease normally prevents reversing recent transfers. A
sustained producer may send additional batches in the same direction to
idle peers. A parked former sender may accept a new group of siblings.

A pressure split can happen before the coordinator has evidence that
the producer is stuck. Once a stall is confirmed, the sender can export
the remaining work after the shorter of the configured cooldown and stall
threshold, measured from the last transfer. Repeated fresh transfers
restart this interval. During the original cooldown, a receiver can
accept another rescue if it has drained, has an unused reserve behind a
stalled empty queue, or has made dequeue progress since the previous
sample. It cannot send that batch back. A reserve taking over the
same lane changes only the driver and preserves any inter-owner lease.
[Progress tests and timing controls](../experiments/rescue/README.md)
cover both sides of the lease.

Stalled owners take priority during a scan. The old driver finishes its
current poll, publishes any wake to the current driver, and then parks.
There is no migration of an executing stack.

A threshold is a lower bound on evidence, never a deadline. Detection takes
additional samples and OS scheduling time. Contention, cooldown and a
descheduled coordinator can all extend it. A CPU-bound poll can look like a
blocked poll. When every physical worker is blocked, the scheduler cannot
guarantee progress. Avoid synchronous waits in async code. Use the blocking
pool for synchronous operations or a bounded CPU pool for sustained computation.

## Finite groups of siblings

One parent can spawn a whole group and return between coordinator samples.
For a previously empty queue filled in one poll, the owner records the
FIFO length at the poll boundary. It leaves the hot slot local. This path
requires at least `max(16, overload_threshold)` new siblings and an idle
peer. The owner can wait for up to 64 tasks per participant, including
itself and at most seven helpers. This gives limits of 128, 256 and 512
tasks at two, four and eight owners. A higher configured threshold skips
the sample. The coordinator can still split earlier under ordinary pressure.

The owner times two driver turns. If these take less than 16 µs, it
extends the same sample for two more turns. This matters when the hot
task and FIFO head both happen to be cheap. The time includes OS
preemption. Only qualifying groups need these clock reads.

| Time for the sample | Response |
| --- | --- |
| Under 2 µs | Let this owner keep the group. The ordinary coordinator rules still apply. |
| 2 to under 16 µs | For at least 128 siblings, offer full blocks of 64 from the original FIFO prefix. |
| At least 16 µs | Invite idle helpers to take pairs. A coordinator observation can also qualify a slow first turn. |

The next qualifying group of the same width can reuse an expensive
sample once within 16 ms. An ordinary sample of at least 128 siblings
allows earlier 64–256 task transfers during the next wide poll. The
source remeasures service without offering those tasks again. A producer
that exceeds the waiting limit can distribute whole blocks while still
inside the poll. The previous wide queue peak helps size these blocks.
Each such transfer keeps at least 64 tasks with the producer.

A cheap group at or above the waiting limit can instead trigger a
gradual release on the next poll. For each task the previous group had
beyond that limit, reduce the threshold for an early offer by one,
starting at the limit plus 64 and stopping at 128. Check at the same
queue watermarks as other wide groups. This avoids activating all helpers
just because a cheap group gained one task. The observation expires
after 16 ms. After a split the owner can sample the remaining work to
refresh its estimate, with no invitation to take the same group again.

The invitation identifies one source and one producer turn. Each helper
gets two entries on its ordinary queue before it can poll either. When
the queue drains, it checks incoming work first. If still empty, it drops
its own lock, acquires the named source lock, and tries its own queue lock
without waiting. A successful refill deposits another pair. A failed
refill ends the invitation. Local FIFO pops and refills both reduce the
original count. New arrivals cannot increase it. Transfers, driver changes
and parking invalidate offers. Refills expire after 16 ms and do not renew
the source cooldown.

If a costly two-turn sample cannot enlist any helper, the owner can
try once more after two additional turns of useful work. For example,
another worker might be updating the idle list. Even one successful
invitation ends this retry path. No extra worker wakes up to look for work.

The original group therefore bounds both the work and the number of
checks. There is no separate list of tasks that shutdown or stall rescue
could overlook. The [unit tests](../src/scheduler/burst/tests.rs) exercise
stale invitations, later arrivals and the wide-burst boundary. The
[progress tests](../tests/scheduling.rs) block both the source and a helper
while a third worker reaches the queued siblings.

One receiver lease exception matters when independent requests arrive in
succession. An owner may have helped with a previous request and returned
to an empty queue. If it takes one external root directly from an otherwise
empty inbox, that root's **first** poll can offer its own newly spawned
siblings. The item retains its eligibility when the coordinator drains
the inbox first. The worker checks it again on dequeue, so an intervening
wake cannot claim the exception. All the normal depth and service tests
still apply. A buffered batch, a migrated parent or a subsequent wake
does not qualify. This keeps
an unrelated request from waiting for the previous group's cooldown while
protecting previously moved tasks from bouncing back.

## Optional single-owner I/O batching

On a pool with the `tokio` feature, `enable_io()` or `enable_all()` starts a
dedicated Tokio driver. By default it wakes workers immediately and goes straight
back to servicing readiness. This can be expensive with one queue owner
and many concurrent socket exchanges.

`io_batching(true)` is opt-in. It takes effect only with I/O enabled and one
owner, including the case where more workers are parked as reserves.
Worker notification is still immediate. When the driver thread itself
wakes a task and the queue reaches 24 ready tasks, it records a
thread-local hint. Before its next park, the same driver may take a
single timed wait if the queue is still deep and there has been dequeue
progress since its last request.

The driver tries the queue lock once. The wait releases the lock.
Owner drain and shutdown signal the condition variable. A 64 µs timeout
request lets the driver continue if the poll stalls. No retry occurs on
a spurious notification, timeout or unchanged poll count. The OS and
mutex reacquisition can extend elapsed time. Unrelated I/O, timers and
tasks compiled against stock Tokio can all see additional latency.
Check `metrics().io_waits` for the number of requested waits. See the
[socket and timer study](../experiments/echo/README.md) before opting in.

## Reading counters

`Runtime::metrics()` samples owners one at a time. Treat concurrent snapshots
as approximate. For exact totals, finish the measured work first.

For repeated live reads, keep one `let view = runtime.metrics();` and call
`view.num_alive_tasks()` or `view.spawned_tasks_count()`. Constructing a new
snapshot also locks the queues to read the other statistics. Both live
methods scale with the number of owners. They count admissions and
retirements at the task's original home even when another worker runs it.

The live count checks for completions before and after reading each owner's
two admission totals. If these checks disagree twice, it locks that queue
and inbox in that order for one sample. This protects a sleeping task's
contribution while short jobs come and go. Owners can still change between
samples. The result is unsuitable as a synchronization barrier.
The [live count study](../compat/tokio/counts/README.md) covers idle reads,
sampling during active joins and changes to the cost of spawning tasks.

- `spawns` counts accepted tasks, including roots in the inbox.
  `nested_spawns` counts submissions from a worker of this runtime.
- `polls` counts runnable dequeues, including cancellation processing.
  `live` includes pending tasks. `in_poll` includes superseded drivers.
- `batches` counts cross-owner batch transfers. `handoffs` counts driver
  changes. `moves()` counts entries actually dequeued on a different
  physical worker than the worker designated at queue insertion, split
  among `overload_moves`, `delay_moves` and `stall_moves`. Subsequent
  wakes on a new owner are local unless moved again.
- `parks` counts condition waits. It cannot substitute for OS context
  switches or system calls. `coordinator_checks` counts active scans.
- `num_workers()` includes parked reserves and excludes temporary helpers,
  the coordinator, I/O driver and blocking pool. On a current-thread runtime
  it reports one logical worker while `worker_threads` is zero.

The public fields are snapshots. Live metric methods can observe changes
after the snapshot. With `--cfg tokio_unstable` and feature `tokio`, the
optional task hooks and poll-time histogram observe Unslow jobs. Some
metrics have no equivalent event. For example, a transfer to a named
recipient does not increment a Tokio work-steal counter. See the
[unchanged upstream tests](../compat/tokio/README.md) for the known gaps.

## Cancellation and shutdown

A `JoinHandle` detaches its task on drop. `abort()` asks for cancellation
and schedules a wake. A ready result or panic from an already running poll
can win the race. The join handle itself can be polled again after losing
a `select!` race. A `JoinSet` owns its tasks and aborts them on drop. Its
slot queue is signalled once per completed result and does not scan all
pending tasks. `detach_all` disassociates even racing completion signals.

Dropping the runtime stops new submissions, closes queues and drains
suspended tasks. A stale handle returns a cancelled join. User destructors
run outside scheduler locks. Drop normally waits for worker threads. Drop
on one of this runtime's workers or helpers avoids joining itself.
`shutdown_timeout` limits the wait for workers after synchronous cancellation.
`shutdown_background`
skips the thread joins, although cancelling idle futures can still run
their destructors on the caller. A poll that never returns cannot be
forcibly cancelled. Do not rely on abort to interrupt blocking calls.
The [task and wake protocol](tasks.md) describes how polling, waking,
joining and cancellation transfer ownership of a task's data.

## Tokio boundary

The [Cargo feature checks](../compat/tokio/profiles/README.md) cover
applications that retain their original feature lists. With `net`,
`enable_io()` enables socket readiness. With `time`, `enable_time()`
enables timers. The original `tokio` feature includes both. Calling
`enable_all()` enables each compiled driver. On a pool the enabled
services normally share one
current-thread Tokio runtime on a separate thread. Workers and the caller of
`block_on` enter its context. Features `fs`, `io-std` and `full` keep this
context even if both services are off. This lets file and standard stream
operations use Tokio's blocking pool and gives channels a cooperative
budget. A pool
with the lighter `tokio` feature and both services off can run without a
driver. The experimental `enable_alt_timer()` uses a one-worker Tokio
pool for the driver and cannot combine with I/O batching.
A module using `use unslow as tokio;` resolves `tokio::spawn`
and `tokio::task::JoinSet` to Unslow. Dependency code already compiled
against Tokio, and explicit `::tokio::spawn` in a crate using both, use
Tokio's scheduler. A stock task blocking the driver can delay all its I/O.

The dedicated thread holds the pool's Unslow submission context while
driving Tokio, including when Tokio polls a framework's connection task.
An application handler on that thread can call the alias's `spawn`.
The child goes to an owner as an external root. Its own descendants inherit
that owner normally. The original stock task stays on Tokio and sees
`worker_id() == None`. Both Unslow workers and the dedicated driver
reject `block_on`, including while another pool is temporarily entered.
This context does not propagate to other Tokio runtimes, arbitrary
threads or stock blocking-pool threads. Pass an Unslow `Handle` there.

`Runtime::enter()` and `Handle::enter()` return an `EnterGuard` for
synchronous setup. While that guard is alive, `Handle::current()` and
free-standing `spawn` use the selected Unslow runtime. Entering a runtime
with a driver also enters that driver's Tokio context. A bare runtime
leaves the existing Tokio context untouched. Keep guards on the entering
thread and drop them in reverse order. A worker re-entering its own
runtime keeps its worker ID. Inside a different runtime it has no local
worker ID, but still cannot call `block_on`. Dropping the guard restores
the previous contexts, including during unwinding.

Synchronous entry has no poll boundary. External spawns made under a
long-lived guard continue to cycle among owners. With the default
`block_on_batching(true)`, a pool root uses the poll boundary for
grouping. An intervening poll with no submissions clears the hint.
Unentered producers use the pending inbox observations above.

`task::spawn_blocking`, `Runtime::spawn_blocking` and `Handle::spawn_blocking`
use a Tokio blocking pool, created on first use for a pool without a driver.
They return Unslow join handles and install an Unslow submission context
inside the closure. Runtime shutdown lets already-started
blocking closures finish independently. A blocking closure can outlive the
Unslow runtime. The core supports `Send + 'static` spawned futures with
`Send + 'static` outputs. `block_on` accepts borrowed and non-`Send` futures
on the calling thread. `LocalSet` and `LocalRuntime` use Tokio for local
tasks. A `JoinSet` can wait on both local and Unslow tasks. For
`#[tokio::main]` or `#[tokio::test]`, rename the application dependency to
`tokio` as shown in the [setup example](../README.md). The macro expansion
then builds an Unslow runtime.

### Explicit synchronous sections

On a pool, `task::block_in_place` runs a borrowed closure on the calling
thread. The enclosing future remains in its poll. A worker first lends
its physical owner's queue to an available reserve. If no reserve exists,
the pool can start a helper, reusing it on later calls. The queue lock
serializes registration with shutdown. If a watchdog already replaced the
worker, it need not lend the queue again. Returning restores the previous
context and cooperative budget, including on unwind. A helper already in
another poll may finish it independently.

The number of helpers depends on simultaneous explicit blocking sections.
Do not use the worker budget as a limit on that number. Prefer bounded
admission for large blocking workloads. Blocking in place is rejected on
the current-thread caller and its tasks, on the dedicated reactor and in
a local task set. A dependency calling the original Tokio function cannot
initiate this queue handoff.
