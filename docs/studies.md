# Unslow performance studies

These results apply to the revisions and workloads linked below. They include
failed experiments. Compare the same number of completed jobs, the process
CPU used to get them done, and the latency of the slow requests.

[Run the benchmarks](../README.md#matched-benchmark) ·
[Runtime settings](runtime.md) · [Safety and lifetime rules](tasks.md)

## Switching an existing application

The [HTTP study](../experiments/http/README.md) tests a streaming Hyper
application and a basket service that calls a TCP price process. The
[oha comparison](../experiments/http/oha/README.md) changes the scheduler
in the load generator itself. The [Pingora experiment](../experiments/http/proxy/README.md)
checks the runtime in the upstream callback of a reverse proxy. These
studies separate server and client CPU and report tail regressions.
The [32-vCPU Intel repeat](../experiments/http/wide/results/intel/README.md)
uses fresh random orders and a separate longer run.
The [32-core AMD run](../experiments/http/wide/results/amd/README.md)
also tests the proxy and HTTP service with shared and separate CPU sets.
The [connection audit](../experiments/http/KEEPALIVE.md) checks
accepted sockets and distinguishes the two legs of the proxy.
The [worker-count study](../experiments/http/wide/FOLLOWUP.md)
includes a held-out comparison for the service with eight children.
The [longer transfer study](../experiments/http/wide/TRANSFERS.md)
checks uncapped and fixed-rate demand with independent socket counters.
The [load analysis](../experiments/http/DEMAND.md) separates uncapped
rate from cost and latency at the same demand. A [small Lean model](../experiments/dispatch/README.md)
shows how a ready queue can stall even when CPU is available.

The [Tokio compatibility check](../compat/tokio/README.md) runs unchanged
application and test sources with a dependency alias. On Linux, the
original run passed 1,543 of 1,557 cases. The [Cargo feature run](../compat/tokio/profiles/README.md)
passed 1,542. A four-worker socket test timed out. Isolated repeats
found an intermittent timeout with both Unslow versions.
The [matched comparison](../evidence/compatibility/README.md)
includes CPU, throughput and tail regressions as well as wins.
In the [original Tokio scheduler suite](../compat/tokio/PERFORMANCE.md),
Unslow reduced CPU and elapsed time by at least 5% across all six pairs
in 34 of 128 settings. There were confirmed regressions in 35 settings,
including two of those 34. See the [full results](../compat/tokio/TABLES.md).
In a [repeat with the later scheduler](../compat/tokio/dec27/PERFORMANCE.md),
30 settings cleared the CPU and elapsed targets. Across both runs, 27
cleared those two targets and three cleared every improvement threshold.
At four workers the repeat cut chain CPU by 51.5% and p99 by 75.5%,
while median latency rose 28.8%.

## Admission, replies and migration

[One owner and concurrent callers](../experiments/one-owner/README.md)
explains how a native caller can skip waking unrelated threads. On a
shared Linux guest, CPU per local join fell 23–25% in two long
comparisons at 32 and 128 jobs per wave. A clean rebuild reproduced
both gains. The default Tokio-backed caller follows
a different path. Two [placement shortcuts](../experiments/one-owner/PLACEMENT.md)
made posting faster but delayed complete 32-job requests.

[Direct submissions from a `block_on` caller](../experiments/roots/README.md)
can benefit from grouping or spreading, depending on task cost. Across
128 independent jobs at eight owners, turning grouping off reduced elapsed
time by 17.5% for 18,000 rounds of arithmetic per task. With just 32
rounds, it used 9.35 times as much CPU per job. Grouping stays on by
default.

[External submission](../experiments/admission/README.md)
reduced CPU by 88% for large waves of short requests on a Linux guest.
Some smaller, expensive waves used more CPU. [Peer recovery](../experiments/peers/RECOVERY.md)
reduced eight-pair runs exceeding 500 ms from 15 of 60 to zero in an
unchanged application. A sender switching to synchronous replies still
needed a stall rescue.

If an application can yield after a reply and before a long calculation,
[the queue order matters](../compat/tokio/REPLIES.md). With one worker and
that yield, 180,000 sampled replies all arrived in under 100 µs after
the fix. Without a yield they all took at least 100 µs. Two of the
four-worker cases still had worse p99.9 after the fix.

## CPU scaling

The [pool controls for 26ab6fb](../experiments/one-owner/POOLS.md)
give the results for every workload at 1, 4 and 8 CPUs on a shared
Linux guest. Each Unslow pool won 10 of 21 comparisons by medians
in both runs. The eight-CPU chain improved in all twelve pairs, while
socket echo lost at every CPU count. Two injection wins reversed on
p99.9 after the rebuild.

The [three-processor comparison](../experiments/platform/README.md#which-results-held-on-all-three-machines)
covers 2,268 processes on [Intel](../experiments/platform/INTEL.md),
[AMD](../experiments/platform/AMD.md) and [Graviton3](../experiments/platform/ARM.md).
Both Unslow pools beat Tokio on every pinned four- and eight-core chain
pair. They lost every single-core fanout pair under the same CPU, rate
and tail limits. With one worker per core, 8 of 21 settings won on all
three hosts. With four workers per core, 9 won. The extra workers
helped most when a poll blocked.

## I/O, timers and waiting in submission order

With [one socket read and 24 CPU jobs](../compat/tokio/readiness/README.md),
polling the reader on the existing Tokio driver cut worker-submitted read
p99 from 3.51 ms to 60 µs. The time for the whole wave barely changed.
A queue experiment protected the first notification at the expense of
the second. It remains outside the runtime.

For a single cooperative I/O worker, [driving the reactor on the
caller](../experiments/caller/README.md) reduced CPU and tail latency in
the loopback echo test. A [synchronous-root variant](../compat/tokio/DRIVER.md)
kept the same HTTP request code. It reduced server CPU on both ping
loads, but p99 rose at 60,000 requests/s.
[Bounding reactor deferrals](../compat/tokio/TURNS.md) improved caller CPU
and p99 on groups of yielding tasks. Tokio still used about half as much
CPU on that workload.

In [one-worker fanout](../experiments/fanout/README.md), increasing the number
of outstanding children from nine to ten per client changed Tokio's p99.9
from 229 µs to 6.35 ms. The trace separates time before a child completes
from time waiting to observe its result in order. Unslow kept p99.9 below
300 µs in that pinned comparison but had a higher p99 at widths 10 and 16.

## Batch size, sharing and cooldown

See the [scheduling policy](../docs/runtime.md), [task and wake protocol](../docs/tasks.md),
[measurements and regressions](../evidence/README.md),
[CPU scaling study](../regression/studies/scaling/README.md) and
[machine-code and kernel checks](../evidence/kernel/README.md). Four and eight
CPU chain and fanout cases at `3a56fa5` were faster and used less CPU on all
three Linux hosts. One-CPU performance varied. Socket echo and uneven
batches had visible tail-latency regressions. The [sibling burst study](../experiments/bursts/README.md)
measures later changes and explains a cooldown that delayed an unrelated
request. The [adjacent-width comparison](../experiments/bursts/BOUNDARIES.md)
checks when it makes sense to share a group with idle workers. The
[follow-up](../experiments/bursts/INCREMENTAL.md) measures the costs of
activating many helpers for one extra item. A [300-triple test](../experiments/bursts/FRESH.md)
checks how often a new request hits a long wait.

When independent calculations are already available together, the
[task size study](../experiments/grain/README.md) shows a small application
change that helped both runtimes. Grouping eight tiny items per task saved
68% CPU on Unslow at eight CPUs. With only 128 expensive items per wave
it left too little parallel work and increased elapsed time by 357%.

The [comparison at `5ac68ac`](../experiments/bursts/RELEASE.md) includes the
driver bridge and separate CPU affinity controls. With four or eight CPUs
Unslow improved chain CPU and throughput. At one CPU the chain win
disappeared. See [transfer size and sampling interval](../experiments/bursts/TUNING.md)
for the CPU cost of waking helpers and the effect on rescue time.
Use the included workloads to check your mix.

## Reading metrics and waiting for more work

The [live counter comparison](../compat/tokio/counts/README.md) tested
a retained metrics object. At eight owners, process CPU per idle live-task
read fell from 172.68 to 7.74 ns. Stock Tokio used 1.84 ns. Frequent
sampling still costs more than leaving the counter unread. The linked
M2 and x86-64 checks show where the normal reads avoid mutexes.

The [coordinator study](../experiments/coordinator/README.md) held a poll
for 150 ms with nothing queued behind it. At four owners, process CPU
fell from 2,859 to 41 µs and context switches from 492 to one. In a
different test, a child queued after a 10 ms hold started after 34 µs
at the median, down from 158 µs. Each result compares two Unslow builds.

The [cooperative budget experiments](../compat/tokio/credits/README.md)
saved CPU on several workloads. One fewer credit shifted median frame
latency by 165%. The adaptive version corrected most of that cost but
made the eight-worker overflow test 22% slower. Both remain experiments.
