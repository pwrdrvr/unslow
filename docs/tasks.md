# Who owns a task?

An Unslow spawn allocates one [task](../src/task.rs) in an `Arc`. Its address stays
fixed until the future is dropped. Queues, wakers, handles and the suspended
task registry can keep it alive. Only the thread that owns the poll right
can access the future. This distinction lets a `Send` future move to another
worker without requiring `Sync` or `Unpin`.

## Scheduling and waking

The task state is an atomic bit set. These are the ordinary states before
cancellation. The queue and the worker in the middle of an enqueue can each
represent the single scheduled poll.

| Bits | Poll right | Effect of a wake |
| --- | --- | --- |
| `NOTIFIED` | Scheduled | Coalesce with the existing request. |
| `RUNNING` | One worker | Record `NOTIFIED` for that worker. |
| `RUNNING \| NOTIFIED` | One worker | Keep one outstanding request. |
| Empty | Suspended | The first waker sets `NOTIFIED` and owns one enqueue. |
| `DONE`, with any other bits | Finished | No enqueue. |

The worker claims `RUNNING` by compare-and-exchange. A wake is an
acquire-release read-modify-write even when it coalesces. The poll owner
stores its lane number before releasing the task. If a wake races a pending
return, the transition to empty either succeeds first, leaving the enqueue
to the waker, or fails. In the latter case the poll owner can consume the
outstanding wake by transferring its current reference to the queue.

The one enqueue normally goes to the last poll owner. For a displaced task,
[peer recovery](runtime.md#when-work-moves) can instead put that reference
on the sender's empty queue. If this fails, the sender releases its queue
lock before forwarding the reference. Only a successful `RUNNING` claim
changes the poll owner. The original registry still owns suspended tasks.
Cancellation adds `CANCEL` and a notification. The same state transitions
prevent an abort from dropping a future in the middle of a poll.

The poll's temporary `Waker` borrows the worker's `Arc`. Only a reference to
it is passed into user code. Cloning makes an owned standard `Arc` waker
that can leave the poll and cross threads. `will_wake` can return false for
the borrowed waker and a saved clone of the same task. See the
[identity, pinning and external wake tests](../tests/runtime.rs).

## Sleep and shutdown

A ready leaf never needs a registry slot. A task that can become suspended
first registers on its original lane. That lane stays its home even when
the coordinator moves a later poll. This also retains a detached future
that returns `Pending` without keeping a waker. An already scheduled
self-wake can go straight back to the queue.

Shutdown stops admission, closes the queues, detaches their pending work
and registry entries, then runs cancellation callbacks outside queue locks.
An already claimed poll can return a value or a panic. Its worker deals
with a pending return, including the case where shutdown closed the home
before registration. The root passed to `block_on` remains the caller's
future. It is not part of the registry.

Only a previously suspended task can be newly enqueued through a saved
waker. A closed lane can therefore discard that redundant queue reference
and leave cancellation to the detached home registry. This avoids recursive
cancellation through a long chain of join waiters. A self-wake returned
directly by the polling worker can precede registration and must be closed
explicitly. See [shutdown tests](../tests/shutdown.rs) and
[forced interleavings](../tests/interleavings.rs).

## Joining and detaching

The single producer publishes the value and the exclusive `JoinHandle`
consumer publishes a waiter. The two cells have separate ownership rules.

- In `OPEN` the consumer owns the waiter. A repoll can reclaim a previously
  published waiter by changing `WAITING` back to `OPEN`. It takes the old
  waker out before calling any user code. A failed replacement clone
  leaves the handle usable.
- The release transition to `WAITING` publishes the waiter. Completion
  swaps to `READY` with acquire-release ordering after writing the result.
  If it acquired `WAITING`, it alone may take and signal that waiter. If
  the consumer lost the registration race, it acquires `READY` and can
  discard its unpublished waiter and take the result.
- Dropping a handle sets `DETACHED`. A consumer that acquires `READY` owns
  result disposal. If detachment came first the producer disposes of the
  result. The first operation to claim a published waiter owns its disposal.

A [JoinSet](../src/task/join_set.rs) uses one completion signal per slot.
A cancelled `join_next` wait does not consume a result. Detaching all tasks
replaces the signal queue so a late signal cannot address a reused slot.
[Lifecycle tests](../tests/lifecycle.rs) force replacement callbacks to
complete a task reentrantly.

An Unslow handle can also wrap a local task or a blocking job running on
Tokio. For those handles the underlying Tokio task owns execution, waking
and cancellation. Polling converts its outcome into the same result and
error types. A single set can wait for jobs from either source. The
state machine above applies to tasks on Unslow queues.

## Diagnostic requests

With both `taskdump` and `--cfg tokio_unstable`, each home lane keeps a
weak catalog keyed by task ID. This includes queued jobs that have never
suspended. A [dump request](../compat/tokio/dump/README.md) upgrades
entries under the catalog lock, releases it, and uses the ordinary
notification path. The task keeps its queue, identity and exclusive
poll right. A request cannot poll the future on the inspecting thread.

One slot per job coalesces outstanding requests. A tracing poll compares
the address of its borrowed waker with the active thread-local scope.
Its first matching clone or wake samples a backtrace. The scope restores
any previous reading on return or unwind. The publication step takes
the sender out of the slot before waking observers. Finishing a job or
entering a declared blocking section closes outstanding requests.
An idle checkpoint also replies after releasing the lane lock. Closing
the runtime detaches these checkpoints before dropping their senders.

## Limits and checks

The executor contains unwinding panics from polling, dropping the future
and signaling join waiters. A panic in future destruction replaces the
pending outcome. A second panicking payload during error disposal can be
intentionally leaked. Rust's aborting panic mode, process termination and
a destructor that itself panics while unwinding cannot be recovered this
way. A permanently blocked poll cannot be interrupted.

Isolating a panic in a foreign waiter's wake or drop callback is observable.
Four tests in the [compatibility inventory](../compat/tokio/README.md)
expect the callback panic to escape. The executor keeps the other tasks
running but cannot guarantee a broken waiter will observe the result.

The [Linux sanitizer report](../evidence/sanitizers/README.md) includes an
unresolved ThreadSanitizer warning in socket registration with the optional
Tokio driver. A separate stock Tokio control reproduced the same frames.
The default executor passed its ThreadSanitizer run.

Run the default and optional-driver suites in release and debug profiles.
These Miri checks exercise selected transitions and the finite sharing
rules. They need the nightly Miri component and do not exhaust all possible
interleavings.

```sh
cargo test --locked
cargo test --locked --all-features
cargo test --release --locked --all-features
export MIRIFLAGS="-Zmiri-strict-provenance -Zmiri-many-seeds=0..4"
cargo +nightly miri test --locked --lib burst::tests
cargo +nightly miri test --locked --test shutdown closing_a_deep_chain
cargo +nightly miri test --locked --test runtime pinned_future_keeps_its_address
```
