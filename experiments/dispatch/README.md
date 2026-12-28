# When can a spare worker change p99.9?

A scheduler can have spare **CPU** and no way to start a ready request.
The relevant pool is the set of threads allowed and able to start that
request. It might be a single owner, or it might include every worker
that can steal from the owner. A thread inside a synchronous wait or a
long call to `Future::poll` still owns its stack. The OS can interrupt
that thread, but resuming it continues the same call.

## A small checked result

[Dispatch.lean](Dispatch.lean) uses Lean 4.22.0 and its core library.
Run `lean -j1 --trust=0 experiments/dispatch/Dispatch.lean` from the
repository root. There is no dependency on a proof tool to use Unslow.

* **Fixed eligibility.** Suppose every eligible worker already has a
  call that cannot return before time H. A new independent ready job
  cannot start on any of those workers before H. The proof allows any
  choice of worker and queue order. A job accessible to a different
  idle thread violates this premise. Work stealing can help in that case.
* **A tail consequence.** Offer 10,000 independent requests at 1 ms
  intervals. Occupy all eligible workers from time zero until 20 ms.
  The requests due at 0 through 10 ms each take at least 10 ms from due
  time to completion, even if every other request is quick. At most
  9,989 observations are below 10 ms. Nearest-rank p99.9, observation
  9,990, is therefore at least 10 ms. Ten such observations alone
  would be insufficient. The file includes a feasible FIFO witness.
* **One additional worker.** Give one spare immediate access to that
  stream after at most D ticks. It serves in arrival order, with no
  earlier work, no further unrelated interruptions beyond those included
  in the service bound S, and no missing wakeups. If S is at most the
  interarrival gap, completion is at most D + S after each due time.
  The checked example uses 500 µs and 100 µs, hence at most 600 µs.
  These numbers are model inputs. If service takes one tick more than
  the gap on every request, the one-spare schedule falls further behind
  on every arrival, even with instant activation.
* **A utilization threshold is insufficient.** With ten eligible threads,
  three running plus seven blocked and three running plus seven idle
  are indistinguishable to a rule that sees only the running count.
  The former may need another stack, the latter already has seven.

This is a conditional scheduling argument. It does not verify Rust code,
derive a workload distribution or give a real-time guarantee. The controller,
OS, lock acquisition and earlier work must actually allow the assumed service.
A task waiting for an application lock held by the first request is a
different problem. Spares cannot release that lock or submit a request
that a serialized producer has yet to create.

[Tokio's fairness guarantee](https://docs.rs/tokio/latest/tokio/runtime/index.html#detailed-runtime-behavior)
assumes bounded poll durations and a bounded task population.
[Rayon join](https://docs.rs/rayon/latest/rayon/fn.join.html) can help
with other jobs while joining and warns about blocking in the closures.
[.NET](https://learn.microsoft.com/en-us/dotnet/core/runtime-config/threading#thread-injection-in-response-to-blocking-work-items)
already compensates for certain blocking waits. The proof applies to
intervals satisfying its premises on any of them. It doesn't assume that
every runtime always has one thread per core. Prior work such as
[Shinjuku](https://www.usenix.org/conference/nsdi19/presentation/kaffes)
also studies interrupting long requests, a different mechanism from
letting another thread start queued work.

## What to test on the executor

Unslow's [existing policy](../../docs/runtime.md#when-work-moves) can
activate a parked reserve on the same queue before exporting work.
It observes an unchanged poll and ready backlog. It does not measure
machine CPU for this decision. `busy_target(25)` helps choose the
number of owners at construction. It does not target 25% machine use.
A detected stall may have consumed almost no CPU.

Keep three decisions separate in a trial.

1. **Placement.** Prefer the same owner for descendants and wakeups.
   Check that another worker can see the queue or be notified of it.
   Measure time from eligibility to dequeue, including hidden queue time.
2. **Admission.** Hold the CPU allowance and owner count N fixed.
   Compare N workers, N plus a parked reserve per owner, and N plus
   three per owner. Use an unrestricted 2N-worker pool on the same CPU
   set as a separate control. Record handoffs, actual moves, reserve
   occupancy by owner and detection to first poll. An extra worker
   above N covers only owner zero in the current mapping.
3. **Overload.** If a ready queue ages behind a non-returning poll, try
   one bounded rescue. Low thread CPU over the interval suggests a wait
   or descheduling. High thread CPU suggests computation. Check available
   CPU within the process's actual quota and affinity, plus runnable
   pressure. Above saturation a rescue still can prevent a dependency
   stall or favor urgent work, but its CPU comes from other work.
   Bound concurrent replacements, observe before adding another, and
   retire a replacement at a safe poll boundary. Keep the current
   policy as the control. This is an experiment proposal.

Use the same [arrival plan](../http/DEMAND.md) with controlled CPU loops,
synchronous sleeps, ordinary async timers, explicit blocking offload and
a serialized receiver. Vary occupancy from a single hot owner to all owners,
then exhaust every reserve. For running holders keep instruction counts
fixed so preemption cannot make a wall-clock spin do less work. Measure
both short-request deadlines and completion of the long jobs. Include
a no-hold case to expose the cost of sampling. A handoff during a held
poll is a progress observation. An improvement in latency or cost
requires the corresponding measurements.

Existing checks include [reserve distribution](../../tests/reserve_layout.rs),
[late arrivals](../coordinator/README.md), [lease interactions](../rescue/README.md)
and [serialized versus independent submissions](../../regression/applications/arrivals/README.md).
