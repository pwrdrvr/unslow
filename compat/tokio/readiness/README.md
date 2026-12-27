# A socket wake behind 24 CPU jobs

**Keep the current queue policy.** Reserving the front of the queue for
an outside notification helped one waiting read. With two notifications,
the reservation could protect a cancelled task and make the only live
reader wait behind 1,023 siblings instead of one.

A smaller application change worked for this particular one-byte read.
Polling just the read on the existing Tokio driver cut worker-submitted
read p99 from 3.51 ms to 60 µs. All 24 calculations still ran on Unslow.
The time to finish the whole wave barely changed. This is suitable only
for a short, nonblocking poll. Long work there can stall the runtime's I/O
and timers.

[Unchanged application](#unchanged-application) ·
[Setup and placement](#setup-and-reader-placement) ·
[Forced schedules](#where-an-extra-queue-turn-comes-from) ·
[Broader checks](#other-scheduler-workloads) ·
[Reproduce](#reproduce)

## Unchanged application

On shared Linux x86-64 we ran the original `scheduler_wait` application
at 12 workers on eight vCPUs. Each process had the same fixed 960
arrivals and checked 23,040 calculations. There were six seeds in all six
orders of three executables. `base` is Unslow `454db4c`. `remote` adds
[one queue rule](remote.patch) for an already suspended task woken from
outside this pool. `stock` is crates.io Tokio 1.55.0. Application code and
the arrival schedule match across the three. This is an oversubscribed
latency test.

Read time starts immediately before the write. Full completion runs from
the origin stamp before submitting CPU work through the last read or
calculation to finish. All times in the next two tables are µs. Counts
over 1 ms use **2,880 reads per row**.

| Submitter | Build | Read p50 | Read p99 | Read >1 ms | Wake to poll >1 ms | Full completion p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Worker | base | 1,290 | 3,946 | 1,906 | 1,830 | 3,845 |
| Worker | remote | 592 | 1,890 | 210 | 153 | 3,873 |
| Worker | stock | 30 | 1,017 | 104 | 2 | 1,270 |
| Outside | base | 776 | 1,902 | 1,525 | 195 | 1,525 |
| Outside | remote | 947 | 2,402 | 1,505 | 187 | 1,607 |
| Outside | stock | 44 | 1,238 | 87 | 7 | 1,274 |

For the worker submitter, `remote` reduced read p99 in all six pairs.
The median paired change was −56.4% (−69.8% to −32.6%). Full completion
p50 improved in three of six. From outside, read p99 improved in three
and worsened in three. The median of those six **paired changes** was
+0.3%. Comparing the two independent p99 medians in the table would give
a different figure. Stock had lower worker-submitted read and full
completion p99 than `base` in every pair.

The [event-order check](edges.csv) is exploratory. At least 12 CPU bodies
started strictly between the wake and next poll in 1,800 of the 1,830
slow worker-origin wake intervals on `base`. This happened in none of the
153 on `remote`. Of those 153, **148** came from the 234 shuffled waves
with long jobs in both the first and last submission slots. In 136,
the wake arrived during the last-submitted calculation, that calculation
ended before the first-submitted one started, and both ended before the
read was polled again. The timestamps do not identify CPUs, enqueue
times, or the location of the reader in the queue.

[Clipping the two calculation intervals](edges.py) to the wake-to-poll
window and counting overlapping time just once strengthens the distinction.
Their union covered more than 1 ms in all 148 slow long/long cases on
`remote`. On `base`, even short/short had 137 slow cases in 220 shuffles.
The two calculations covered under 100 µs in every one of those 137.

[Process percentiles](original/processes.csv) · [Summary by job order](original/summary.csv)
· [Matched changes](original/pairs.csv) · [Process records](original/log.jsonl)

## Setup and reader placement

A second experiment kept the same `base` binary and used eight balanced
orders with four alternatives including the baseline. Match only within
this series. Each row represents 3,840 reads. The [edits](application.py)
check the SHA-256 of the original client first.

* `threshold` sets `.overload_threshold(16)` on the builder in place of
  the default 32. The async application stays byte-identical.
* `reader` changes only `tokio::spawn(sentinel(reader, tx))` to
  `upstream::spawn(sentinel(reader, tx))`. The aliased `tokio` crate
  is Unslow and `upstream` is the existing Tokio dependency. The latter
  polls that task on the dedicated driver. No worker or driver was added.
* `both` combines the changes. A [separate identity test](placement.rs)
  verifies the Unslow and Tokio handles, driver thread and worker IDs
  under both origins and both thresholds.

| Submitter | Setup | Read p50 | Read p99 | Read >1 ms | Wake to poll >1 ms | Full completion p50 | Full completion p99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Worker | base | 1,241 | 3,506 | 2,449 | 2,430 | 3,730 | 4,746 |
| Worker | threshold | 645 | 1,599 | 1,459 | 1,453 | 1,764 | 3,877 |
| Worker | reader | 21 | 60 | 10 | 0 | 3,688 | 4,759 |
| Worker | both | 18 | 47 | 17 | 0 | 1,450 | 2,281 |
| Outside | base | 918 | 1,681 | 1,877 | 106 | 1,305 | 2,329 |
| Outside | threshold | 579 | 1,511 | 992 | 42 | 2,294 | 3,486 |
| Outside | reader | 598 | 1,382 | 671 | 0 | 1,325 | 2,395 |
| Outside | both | 542 | 1,198 | 235 | 0 | 2,302 | 3,556 |

Threshold 16 cut worker-submitted full completion p50 by 53% and
**increased** outside p50 by 76% at the paired median. The signs held
in all eight pairs. At this revision the threshold also controls how
soon a `block_on` root groups consecutive submissions. A fresh poll can
send jobs 17 through 24 to one owner at 16, while 32 spreads all 24.
The [runtime guide](../../../docs/runtime.md#from-admission-to-completion)
describes why changing this single value changes several mechanisms.

A [follow-up with the original reader](../../../experiments/roots/README.md#a-socket-read-and-24-independent-calculations)
held the threshold at 16 and disabled caller grouping. Whole-wave
p50 fell 31% for outside submissions, while read p50 rose 75%.
The follow-up uses `both` for the two builder settings. Here it
refers to the lower threshold and a reader running on the driver.

Stock placement of the bounded reader alone reduced worker read p99 in
all eight pairs, by a median 98.3%. Outside, it reduced read p99 in
seven. Even with zero wake-to-poll intervals over 1 ms, **671** outside
reads exceeded 1 ms from the write. Poll placement cannot remove a delay
that precedes waking the reader.

[Process percentiles](application/processes.csv) · [Summary by job order](application/summary.csv)
· [Matched changes](application/pairs.csv) · [Process records](application/log.jsonl)

## Where an extra queue turn comes from

One owner has a FIFO and a slot for a recent wake or child. It must give
older work a turn after three consecutive polls from that slot. A task
waiting on a socket can wake during poll three, go to the front, then
lose its place when the required FIFO poll completes. Completing that job
wakes the parent waiting on its join. The parent takes the slot and the
socket task goes behind the whole backlog.

[The small test](order.rs) reproduces the order without a socket, a
timer, a second worker or a race on clock time. A channel holds a poll
until a thread outside the pool has notified a suspended task. We count
how many ordinary sibling bodies have started at the next poll of that
task. One more child is used to reach the three-turn limit. Its body is
excluded from the count. All handles are joined, including a cancellation
control. The application checks the sum of job IDs.

| Intervention | Unslow 454db4c | [Protect across a FIFO turn](owed.patch) | [Protect outside wakes](remote.patch) |
| --- | ---: | ---: | ---: |
| Notify during turn three, wait for the first sibling | N | 1 | 1 |
| Same notification, wait for the last sibling instead | 1 | 1 | 1 |
| Notify after the FIFO poll has started | N | N | 1 |
| Spawn a new child after notification | N | N | 1 |
| Notify from this worker | N | 1 | N |
| Cancel the first FIFO job | N − 1 | 0 | 0 |

N ranges over 2, 7, 23, 31, 127 and 1,023. Each cell gave the indicated
answer 100 times per N. An owned wake also agreed with three repeated
borrowed wakes. [Replay all 12,600 schedules](order.py).

The `remote` build remembers whether a pending task reached the slot
through an outside wake. While older FIFO work remains, a new arrival
queues behind that work instead of displacing the task in the slot.
The check is under the existing queue lock. This is a scheduling
experiment. It cannot tell critical reads from other notifications.
It does not preempt a running poll. Local wakes cannot obtain this reservation. They can be delayed by it.
Coalesced wakes during a poll and explicit FIFO mode retain their
previous placement rules.
Only `remote` advanced to timed comparisons. The first alternative missed
both the notification during a FIFO poll and the new child case.

## What the original application measures

The [pinned application](../sources.sha256) is `scheduler_wait.rs` from
Tokio `50f229db`. After warmup, each process schedules 960 waves, one
every 10.4 ms. Each group of six randomizes both origins and three job
orders. Both origins see the same shuffle, long jobs first, and short
jobs first. Each wave arms a Unix socket read, submits 12 long and 12
short calculations, then writes one byte. It verifies the byte, the
initial pending poll and the completing poll, joins all tasks, and checks
each calculation. We kept the original order of joins.

* **Worker** means a spawned task submits the wave. **Outside** means
  submission in the calling thread's `Runtime::block_on` future.
* `lag` runs from the scheduled due time to the origin stamp after arming
  the socket. `submission` ends at the first CPU job's submit stamp.
  `write` runs from origin to just before the write.
* `reader` runs from the write stamp to the end of the read. `write_wake`,
  `wake_poll` and `poll` divide that time at the waker and the next poll.
  The waker records its stamp **before** forwarding the wake. The middle
  interval includes forwarding and any wait to enqueue. It cannot measure
  queue residence alone.
* `jobs` ends at the last calculation to finish. `complete` ends at the
  later of that finish and read completion. Both start at origin.
  `due_complete` also includes `lag`. The end stamps are in the task
  bodies. A later join observation, destruction or runtime shutdown is
  outside these times.

[The replay](report.py) keeps integer nanoseconds until presentation.
Each process contributes 480 reads per origin, or 160 per job order and
origin. Tables use medians of process percentiles, never a percentile of
the merged distribution. Individual p99.9 values equal the maximum for
these read sample counts. The paired tables show the median and range of
changes at identical seeds. A missing ratio means a zero baseline.
Whole-process user time, system time, context switches and guest tick
counts cover both origins together, including warmup and printing.
No launches were trimmed for guest contention.

## Why the second notification changes the decision

[The second test](duo.rs) suspends two observers. While a single worker
is held in its third direct poll, the outside thread wakes A and B, in
that order. The parent waits for the last ordinary sibling first. Values
are the number of ordinary siblings that started before B's next poll.

| What happens before B wakes | base | owed | remote |
| --- | ---: | ---: | ---: |
| Wake A | 1 | 1 | N |
| Cancel A, then wake A | 1 | 1 | 1 |
| Wake A, then cancel A | 1 | 1 | N |

The new flag reflects the wake that originally queued A. A cancellation
after that wake coalesces into A's existing entry. B can lose its turn
to a task that will never poll user code again. The same outcome occurred
in every repeat, up to N = 1,023. The [complete 10,800 schedules](duo)
include the opposite join order. With both observers live and the parent
waiting for the **first** ordinary sibling, the original policy delayed
both, `owed` delayed A and `remote` delayed B.

The initial attempt at this extra control reused one Cargo target
directory for three local packages of the same name and version. All
three diagnostic executables had the same hash. We discarded those
results, forced fresh compiles of the library and the clients, and
checked Cargo's artifact records. All [15 rebuilt executables](rebuilt.sha256)
were distinct. The single-observer schedules replayed exactly. All six
readiness binaries and all three scheduler probe binaries matched their
previous builds byte for byte. The published build script isolates each
variant's target directory.

## Process costs and late arrivals

Totals use complete processes. CPU is additive across threads.
`Switches` is the sum of voluntary and involuntary process switches.
`Steal` is the guest-wide stolen ticks divided by all guest ticks during
those launches. It is a contention indicator, with different exposure
between the two series.

| Series | Arm | Processes | User s | System s | Switches | Steal |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Original | base | 6 | 42.677 | 1.968 | 175,164 | 1.19% |
| Original | remote | 6 | 43.095 | 1.793 | 167,533 | 1.02% |
| Original | stock | 6 | 42.673 | 1.407 | 84,963 | 0.75% |
| Application | base | 8 | 55.774 | 1.653 | 219,573 | 0.54% |
| Application | threshold | 8 | 54.908 | 1.439 | 214,866 | 0.28% |
| Application | reader | 8 | 55.383 | 1.868 | 218,590 | 0.34% |
| Application | both | 8 | 55.519 | 1.987 | 207,776 | 0.55% |

Median paired CPU differences from the corresponding `base` ranged from
−2.4% to +0.5%. Each arm had both gains and losses. Fixed arrival times
dominate elapsed time. A shorter read here does not establish a higher
saturation rate.

Of 17,280 original waves, 130 had a first submission more than 1 ms past
due. In 129 there was no previous measured completion past that same due
time. The application comparison had 49 such submissions in 30,720 waves,
all without a previous measured overrun. This does not isolate the cause
of the late start.

[Whole-process maxima](periods.csv) and individual late-wave counts use
separate columns. For example, four original waves finished more than
10.4 ms past their own due time, all in the **same** `base` process. No
application wave exceeded that cutoff. No process in either study had a
maximum above 20.8 ms. The second series also preserves wall-clock launch
brackets in nanoseconds. Both series use monotonic intervals for the
measured work.

## Other scheduler workloads

The independent [control screen](screen.py) ran all 32 original
`scheduler_probe` workloads at their full work counts, with one, four or
eight workers. Each setting has six pairs. Adjacent blocks reverse the
case and executable order. This compares only `base` and `remote` within
Unslow. It adds no Criterion, HTTP or stock performance results.

All **1,152 processes** passed the [work and order checks](controls.py).
The [upstream limits](limits.csv) classified 215 metrics within budget,
280 inconclusive and none a confirmed regression. Only 11 of 96 settings
put every applicable metric within budget. No active setting reduced CPU
and elapsed by at least 5% in all six pairs. The six-pair interval spans
the observed minimum and maximum. Wide intervals leave substantial
uncertainty. The original `earlier` and `idle` controls logged zero owner
polls in all 72 launches combined. They cannot demonstrate any change to
worker order.

Selected median paired changes, in percent. Lower is better. The
[full table](controls.csv) retains both positive and negative changes,
per-process system and user time, switches and a low-steal sensitivity.

| Work | Workers | CPU | Elapsed | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Blocking | 8 | −17.3 | −6.7 | −13.7 | −29.5 |
| Deadline tightening | 8 | −7.8 | −8.4 | −1.2 | −2.4 |
| TCP | 4 | −7.1 | −8.5 | −21.1 | −18.9 |
| Unix stream | 4 | −13.5 | +6.7 | +10.2 | +16.7 |
| Frames | 4 | +7.5 | +16.1 | +38.9 | +23.6 |
| Overflow | 8 | +4.7 | +7.9 | +12.9 | +11.9 |

For example, the four-worker frames p99 change ranged from −2.9% to
+170.5%. Both directions occurred. The guest recorded 9,493 stolen ticks
in 1,510,183 host ticks. The counter covers the whole guest, including
startup and shutdown for each process. The main comparison includes every
launch. `low_steal_cpu_pct` includes pairs with at most 1% stolen ticks
in each member.

The linked x86-64 [baseline](asm-base.csv) and [candidate](asm-remote.csv)
have 106 and 115 instructions in `Queue::push`, each with two explicit
`lock` sites. `Lane::push` goes from 294 to 302 instructions, retaining
three explicit `lock` and three memory `xchg` sites. These are static
counts, including cold and unwind paths. They do not measure how many
instructions or lock operations executed. The change took no new queue
lock and added no worker probes.

## Reproduce

[Raw original times](original/times) · [Raw application times](application/times)
· [Control launches](controls.jsonl.gz) · [Per-process peaks](periods.csv)
· [Forced order checks](order.py)

Python 3.11 or later with the standard library suffices to replay the
retained traces, work counts and summaries. From this directory run

```sh
python3 -B order.py
python3 -B report.py original
python3 -B report.py application
python3 -B periods.py
python3 -B edges.py
python3 -B controls.py
python3 -B -m unittest -q
```

To rebuild, use Linux with GNU binutils, `patch`, Git, Rust and Python.
These results used x86-64, Rust 1.97.1, eight shared vCPUs and default
affinity. Set `TOKIO_REPO` to a checkout containing the upstream research
commit `50f229db936b630c423c5fb2b7facf7d5772fe31`. It is needed for the
benchmarks and their original scoring code. The normal library and examples
do not depend on that checkout. Run from the Unslow repository root,
with a full history containing `454db4c` and a new output directory.

```sh
set -eu
d=$PWD/compat/tokio/readiness
w=$PWD/target/readiness
mkdir -p "$PWD/target"
bash "$d/build.sh" "$w" "$TOKIO_REPO"
src="$w/tree-base/source"
for study in original application; do
    python3 -B "$d/readiness.py" "$d/.." "$w" "$study"
    python3 -B "$d/report.py" "$study" --directory "$w/$study" --write --upstream "$src"
done
for rep in 0 1 2 3 4 5; do
    python3 -B "$d/screen.py" "$d/.." "$w" "$rep"
done
cat "$w"/pair-[0-5].jsonl | gzip -n > "$w/controls.jsonl.gz"
python3 -B "$d/controls.py" --directory "$w" --write --upstream "$src"
python3 -B "$d/periods.py" --directory "$w" --write
python3 -B "$d/edges.py" --directory "$w" --write
```

To check the archived percentiles and limits against the upstream
implementation, run `report.py` for each study and `controls.py` with
`--upstream "$src"` and omit both `--write` and `--directory`.
[The build](build.sh) applies separate patches to source exports, checks the
runtime hashes, stages the 401 original files with [one lock](../Cargo.lock)
and uses `--cfg tokio_unstable` in the client workspace. Only the setup and
reader controls compile edited copies of the readiness client. Binary hashes
must remain fixed within a comparison. They can change on a different build
path. The comparisons take tens of minutes. Use one machine at a time without
other benchmark work.
