# Sleeping behind occupied workers

When every active owner is still in the same poll and all queues are empty,
a periodic check has no work to rescue. After eight stall thresholds
(4 ms by default), Unslow now parks the coordinator too. An arrival behind
a previously observed stall requests a new check immediately. A worker
already running a poll keeps that poll.

**Four owners, one worker each, 150 ms with one occupied poll and no
waiting job.** Process CPU fell from 2,859 to 41 µs, system time from
1,965 to 26 µs, and context switches from 492 to 1. In a separate
[late child test](plain.rs), the median delay to start a child behind a
10 ms hold fell from 158 to 34 µs. The benefit is specific to occupied
workers with empty queues. Idle pools already slept.

## What changed

1. A periodic scan must observe every active driver in a long, unchanged
   poll with no work queued. A missed lock keeps the original timer.
2. Under the coordinator's wait mutex, try each queue and its inbox again.
   Reject a changed turn, a nonpolling driver, a pending invitation, queued
   work, or a contended lock. Never wait for a queue with the wait mutex
   held. Publishers take the opposite order.
3. Arm the active queue and the inbox under their locks. An arriving
   producer or a driver that drains its inbox first goes through the same
   notification path. A partial arm can safely remain in place. The next
   publication clears it and checks whether there is a sleeper.
4. A nested spawn, suspended task wake, cancellation or requeued self-wake
   on an armed queue requests a fresh scan. An idle lane becoming active
   restarts the normal sampling timer. A shutdown signals the same wait.
   The transfer conditions, cooldown and limits still apply.

The code and [nine tests](../../src/scheduler/quiet_tests.rs) landed at
[454db4c](https://github.com/pwrdrvr/unslow/tree/454db4c549ca49aea7d9b50f2525a300585a02ea).
The timing study isolates the change on `7c3cc1c`, before the separate
[live count change](../../compat/tokio/counts/README.md). The tests also
run on the [combined source](combined.sha256).

## Late work and saturation

Six pairs per row reversed build order. Each process runs 24 rounds.
A parent announces entry into its poll, the test thread waits 10 ms, then
the parent spawns a child and waits synchronously for a reply. Only a
different worker may supply it. The timer spans spawn through child entry.
Each child returns its checked ID. The parent joins it before the next
round. The wall and CPU windows include the deliberate waits. Each p99
is the maximum of 24 samples, so the table labels it as such.

| Owners | Workers | Median child start µs | Median of process maxima µs | Paired process CPU |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 4 | 213 → 22 | 321 → 322 | −30.3% |
| 4 | 4 | 158 → 34 | 315 → 81 | −20.7% |
| 4 | 16 | 199 → 46 | 328 → 108 | −18.7% |
| 8 | 8 | 176 → 51 | 322 → 115 | −23.0% |
| 8 | 32 | 192 → 56 | 341 → 126 | −29.0% |

All 30 pairs lowered process CPU and median child start time. At one
owner with four workers, three process maxima improved and three worsened.
A single physical worker cannot progress in this test and has no coordinator.
Without a free worker or a poll returning, work can still wait indefinitely.

## Check the threshold in one executable

The [diagnostic patch](probe.patch) counts actual sleep entries and
wakeups. The same executable selects the prior behavior, 4 ms, or 6 ms
at construction. Each six-process order rotation covers every permutation
of those three settings. This isolates the policy from build layout. All
other scenarios use separate uninstrumented builds as an additional control.

In 30 hold windows with at least two physical workers the old behavior
performed 14,650 checks. Both enabled settings had already parked in
all 30 before timing and performed zero checks in those windows. For
720 late children in each enabled setting we observed exactly 720 sleep
entries and 720 recalls. Checks with a 4 ms setting fell from 24,261 to
11,306 across those windows. In the fully idle case **all** modes took
zero checks.

The boundary test varies the pre-spawn delay. Each cell below uses four
owners and four workers. The delay is requested from the test thread
after the parent reports entry. Observation starts on a later scan, so
the 4 ms threshold is approximate in this experiment.

| Requested gap µs | Prior median start µs | 4 ms | 6 ms | Immediate recalls at 4 ms / 144 |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 863 | 868 | 878 | 0 |
| 2,000 | 267 | 255 | 253 | 0 |
| 3,750 | 92 | 102 | 111 | 0 |
| 4,250 | 194 | 140 | 188 | 34 |
| 6,250 | 192 | 30 | 43 | 144 |
| 10,000 | 173 | 41 | 42 | 144 |

The medians fluctuate with scan timing even before the policy activates.
The 4 ms choice covered all 144 arrivals at 6.25 ms, compared with 62
at the longer threshold. Neither setting provides a deadline.

## Useful-work controls

Each task runs a deterministic integer loop and each answer is recomputed
after timing. All configurations use a fixed CPU budget of 1, 4 or 8 and
either that many workers or four times as many. Linux affinity covers
logical CPU IDs zero through budget minus one. The calling thread and the
coordinator share that mask.

| Workload | Work held fixed per budget | Latency sample |
| --- | --- | --- |
| `compute` | One 64-million-iteration task per owner | Completion of the wave |
| `light` | 4,096 tasks of 16,384 iterations | Completion of each wave of N |
| `waves` | 32 waves of N tasks, two million iterations each | Completion of each wave |
| `slots` | 192 tasks of varying cost, N in flight, replenish on response | Individual submission to first poll |
| `idle` and `hold` | 150 ms, zero or one occupied worker after a 10 ms settling delay | No per-task sample |

In `compute` the diagnostic 4 ms policy reduced checks from 7,830 to
497 over 30 windows. Four-owner, four-worker uninstrumented median
switches fell from 502 to 41 with paired CPU −1.2% and elapsed +0.6%.
Fewer switches alone do not establish greater throughput.

The 4 ms diagnostic policy never entered this sleep in `light`. It entered
eight times across the `waves` windows and twice across `slots`. Retain
the mixed controls. At eight owners and 32 workers the separate builds
showed `waves` CPU +1.7% in the paired median, with all six higher.
`light` elapsed rose 10.6% in the paired median, with four of six higher.
Source changes also affect binary layout. Timing outside the intended
condition is too variable for a general speedup claim.

## Kernel and machine code

Linux x86-64, eight shared vCPUs, Rust 1.97.1, release profile with the
`tokio` feature. The benchmark does not enable a reactor. No windows
were excluded. Guest-wide steal ticks around each complete process
totaled 399/193,629 (switch), 63/33,088 (boundary) and 305/130,277
(separate builds). These cover all CPUs and extend beyond the timed work.

Whole-process `strace -f -c` of `hold 4 1`, separate from the timings,
reported [518 futex calls](normal.trace) before and [33](wait.trace)
after, including 489 and 11 errors respectively. The [instrumented
build](probe.trace) recorded 37. Counts include startup and teardown.
Timing and scheduling under tracing can change materially.

In the linked `compare` program [before](normal-asm.csv) and
[after](wait-asm.csv), `Lane::start` grew from 173 to 178 counted
instructions and retained one explicit lock and one memory exchange
site. The separate `arm_empty_polls` body contains the two lock sites
for the try-lock checks. Static sites include fallback paths and padding.
[Instrumented counts](probe-asm.csv) are provided separately.

## Reproduce

From the repository root, compare all saved answers, launch orders,
binary identities and contrasts with Python 3.10 or newer. Also verify
the [combined run](combined.jsonl.gz) against the original case results.
All 197 programs compiled on the combined runtime. The 1,557 case
outcomes matched individually, including 12 assertion failures and two
timeouts. All seven construction and engine identity controls passed.
The combined build also passed 139 default, 179 all-feature debug and
release, and 193 unstable all-feature tests. The nine coordinator tests
passed another 100 consecutive release repetitions.

```sh
set -euo pipefail
d=experiments/coordinator
python3 -B -m unittest discover -s "$d"
for mode in switch boundary build; do
    python3 -B "$d/replay.py" "$mode" "$d/$mode-raw.csv.gz" | cmp - "$d/$mode.csv"
done
python3 -B compat/tokio/turns.py check-tests --data "$d/combined.jsonl.gz"
cargo test --locked --release --all-features --lib quiet_tests
```

For a fresh Linux run use GNU patch, objdump, strace, taskset and a new
output directory. The builder reconstructs the two isolated schedulers
and the diagnostic from the pinned commits and verifies the source hashes.
Use `--prepare-only` after the output path to stop after verification.

```sh
set -euo pipefail
d=experiments/coordinator
out="$PWD/target/coordinator"
mkdir -p target
bash "$d/build.sh" "$out"
for mode in switch boundary build; do
    python3 -B "$d/matched.py" "$out" "$mode" 0 6 > "$out/$mode-raw.csv"
    python3 -B "$d/replay.py" "$mode" "$out/$mode-raw.csv" > "$out/$mode.csv"
done
```
