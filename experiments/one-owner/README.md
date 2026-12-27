# Waking a caller that is already running

A thread running `Runtime::block_on` often finishes a child and wakes the
root future itself. On Unslow's native current-thread scheduler this used
to take the queue lock and signal every caller. A separate trace of 32
joins per call counted **38,024 futex calls** even though the untraced
runs had a median of one voluntary context switch. Checking which root
could be asleep brought the trace down to **7**.

[26ab6fb](https://github.com/pwrdrvr/unslow/commit/26ab6fb2947576c158a9b78af6d94113630c4893)
adopts this change. It applies to `Builder::new_current_thread()` without
the `rt` feature, and to current-thread applications that explicitly
select `separate_driver(true)`. Applications need no source change. The
default caller with `rt` uses a Tokio reactor and a different wake path.
The multi-thread scheduler uses its own worker signals.

- [Why we kept the single-owner placement code](PLACEMENT.md) covers
  two rejected shortcuts and the original six runtime setups.
- [The 1, 4 and 8 CPU pool comparison](POOLS.md) checks the unaffected
  pool path against stock Tokio. It includes wins and losses.
- [A clean rebuild](#a-clean-rebuild) repeated the fixed grid. A
  [standalone application](#standalone-application) checked the native
  caller with no Tokio dependency.
- [Reproduce the study](#reproduce-the-study) with archived or new data.

## Cost of a local join

Each process submitted 1,048,576 short jobs in equal waves from inside
`block_on` and took the handles in submission order. The clock starts at
submission and stops at join observation for each job. A late observation
can reflect an earlier sibling. Each of twelve blocks contained each
combination of two builds and three runtimes exactly once on one allowed
Linux CPU. The measured window includes the caller and any reactor thread.
Both Unslow variants use the same owner queue for spawned tasks.

| Jobs per wave | Runtime | CPU ns/job | M jobs/s | p99 µs | p99.9 µs |
| ---: | --- | ---: | ---: | ---: | ---: |
| 32 | Native caller before | 515 | 1.94 | 15.02 | 22.38 |
| 32 | Native caller after | 383 | 2.61 | 10.97 | 17.38 |
| 32 | Default Unslow caller after | 335 | 2.98 | 13.44 | 18.44 |
| 32 | Stock Tokio caller in the new build | 258 | 3.87 | 9.18 | 15.83 |
| 128 | Native caller before | 488 | 2.05 | 54.17 | 64.52 |
| 128 | Native caller after | 374 | 2.68 | 37.25 | 48.70 |
| 128 | Default Unslow caller after | 325 | 3.08 | 37.82 | 44.69 |
| 128 | Stock Tokio caller in the new build | 256 | 3.90 | 27.26 | 36.74 |

These are medians across processes. Looking at [changes within each
pair](long-pairs.csv), native CPU fell 24.9% at 32 and 23.1% at 128.
CPU, elapsed, p99 and p99.9 improved in all 24 native pairs. The maximum
still rose 10.7% at width 32. At 128, median system time fell from
85.1 to 4.5 ms per process and user time from 431.1 to 386.8 ms. The
median voluntary switch count was zero in both. Stock Tokio's
current-thread setup remained cheaper than either Unslow caller.

**The default caller needs its own control.** At width 128 its p99.9
rose 32.9% in the first 12 short pairs and 15.1% in 24 fresh pairs.
In the long run it fell 7.3%. In a short run, just 33 of 32,768
observations can set p99.9, fewer than one wave. The long run needs at
least 1,049 observations from nine or more waves. Even the stock control
compiled in the two binaries differed by 19.7% at the long width-128
p99.9. Keep the short-run losses in view. These data do not establish
a change to the default caller's scheduling behavior.

## A clean rebuild

We rebuilt from fresh source directories and ran the same ten series on
the same guest. All 18 distinct executable hashes matched, including
the two [pool binaries](rebuild/pool.sha256). This checks the build and
repeatability on that host. It does not sample another machine.

| Wave size | Native CPU change, first | Rebuild | Native p99.9 change, first | Rebuild |
| ---: | ---: | ---: | ---: | ---: |
| 32 | −24.9% | −25.1% | −22.5% | −28.1% |
| 128 | −23.1% | −22.7% | −29.7% | −25.6% |

In the [two widths combined](rebuild/long-pairs.csv), the rebuild
used less CPU and elapsed time in 24 of 24 native pairs and improved
p99.9 in 23. The width-32 maximum fell 2.8% in the median pair, reversing
the first run. The [separate traces](rebuild/kernel.csv) again recorded
38,024 and seven futex calls. With four waiting callers on eight CPUs
the [median park count](rebuild/wait-pairs.csv) fell from 17,876 to zero.

The default caller's width-128 p99.9 changed by −2.9% in the
[first short comparison](rebuild/turn-pairs.csv), +5.0% in the
[second](rebuild/repeat-pairs.csv) and +1.5% in the long one.
None of those percentages describe the native caller.

## Which wake matters?

Each caller polls its own borrowed root. Only one holds the right to run
queued tasks. In the [native loop](../../src/scheduler/current_thread.rs)
a caller consumes `READY` with acquire ordering and polls outside the
queue lock. A wake uses a release exchange to set `READY`. The old state
decides what the waker must do.

1. A running caller needs the bit. It will see `READY` before waiting.
2. Under the queue lock, a caller about to sleep tries to change `IDLE`
   to `ARMED`. An earlier wake defeats this comparison. A later wake sees
   `ARMED`, takes the queue lock and signals after the caller has
   atomically released it into the condition-variable wait.
3. An unrelated signal or spurious return can also release the caller.
   It disarms with a conditional update that leaves `READY` intact.
4. Before waiting, callers set one shared flag under the queue lock. A
   broadcast under that lock clears the flag. New sleepers set it again.
   This avoids unnecessary calls on driver release and task arrival. A
   spurious return can leave the flag set and allow an extra broadcast.

An actual waiter still needs a broadcast. Waking an arbitrary single
thread can leave the only caller allowed to poll the ready root asleep.

### Separate the two checks

One driver repeatedly spawned and immediately awaited 8,192 indexed
jobs. Four other threads waited on their own roots on the same queue.
The [client](others.rs) counted polls of those roots and released them
individually after timing. The table shows medians of 12 fresh processes
per setting with eight guest CPUs allowed.

| Change | CPU ns/job, no other callers | CPU ns/job, four waiting | Voluntary switches with four | Parks with four |
| --- | ---: | ---: | ---: | ---: |
| `base`, prior release | 416 | 16,148 | 20,902 | 17,590 |
| `flag`, shared flag only | 325 | 14,065 | 18,844 | 15,685 |
| `armed`, root state only | 287 | 275 | 0 | 0 |
| `both`, selected | 275 | 281 | 0 | 0 |

The shared flag alone cannot tell which root is sleeping. The high park
counts reflect callers going back to sleep without repolling their user
futures. A different case explains why we retained the flag too. At one
job per call, one allowed CPU and inside submission, adding the flag to
`armed` cut CPU another 14.7% in the median pair and helped all 12 pairs.
At 32 jobs per call `armed` alone sometimes did better.

### Standalone application

The previous measurements built the native caller and a separate driver
with the optional Tokio feature. We also built a [standalone
consumer](native.sh) with default features disabled. Its entire
[dependency tree](native/both.txt) contains the application, Unslow
and libc for accounting. It uses the same spawn and join loop as
[the waiting-caller client](others.rs).

| Allowed CPUs | Other waiting callers | CPU ns/job before | After | Paired CPU change |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0 | 318 | 207 | −35.1% |
| 8 | 0 | 369 | 223 | −37.2% |
| 1 | 4 | 782 | 217 | −72.6% |
| 8 | 4 | 15,884 | 207 | −98.7% |

All [48 before/after pairs](native/wait-pairs.csv) improved on CPU and
elapsed time. With four other callers and eight CPUs, median voluntary
switches fell from 19,425 to zero. This deliberately stresses unrelated
sleepers. The one active caller still waits for each child before
submitting the next. Allowing eight CPUs gives those sleepers room to
run without making that chain parallel. The [192 processes](native/wait.csv.gz)
also include both partial changes. They recorded 18 guest steal ticks
out of 1,396.

### Kernel and machine code

[Independent syscall replays](kernel.csv) use the untraced program hash,
arguments, job count, checksum, spawns and polls. They include startup,
warmup and teardown. No timing from `strace` enters the results.

| Inside, one CPU | `base` | `armed` | `flag` | `both` |
| --- | ---: | ---: | ---: | ---: |
| Futex calls, 1 job × 4,096 waves | 9,224 | 4,616 | 7 | 6 |
| Futex calls, 32 jobs × 1,024 waves | 38,024 | 1,160 | 6 | 7 |
| Default caller, 32 jobs × 1,024 waves | 5 | 5 | 5 | 5 |

With the one-eighth warmup the second line includes 36,864 children
and 1,152 driver releases. The first reduction matches the number of
children. The second is close to the number of driver releases.
Scheduling and tracing can change the other calls.

GNU objdump of the linked x86-64 `modes` binaries showed a memory
`xchg` on the same byte in `Root::wake_by_ref`. The old path continued
to upgrade the weak lane reference when the old byte was zero. The new
path compares it with 2 (`ARMED`) and returns on mismatch, before
the first `lock cmpxchg`. Arm and disarm each have a `lock cmpxchg`
site near the wait. The full [before](base-root.csv) and
[after](both-root.csv) wake bodies both contain four explicit lock
prefixes and two implicit memory exchanges. Those static counts include
cold paths and cannot measure how often the instructions execute.

## Checks and limits

A [two-root state model](parking_model.py) reached 821 states with no
missed wake. It found counterexamples for overwriting an early wake,
unlocking before the wait, forgetting readiness on return and waking
only one caller. It models one wake per root plus an unrelated broadcast
and a spurious return. It assumes atomic modification orders and the
mutex and condition-variable contract. It cannot establish all weak
memory, panic or fairness properties of the implementation.

[Three integration tests](../../tests/caller_parking.rs) exercise a wake
in the last park callback, remote and stale wakers and a queued child
waking one of four other callers. On Linux, 100 release repetitions of
those tests and all 16 current-thread tests alternated between one and
eight allowed CPUs. The nine coordinator tests also passed 100 release
repetitions. The full suite passed 147 tests with default features,
148 with `rt`, 177 with `tokio`, 187 in both debug and release with all
features, and 201 with all features and `--cfg tokio_unstable`. Clippy
with warnings denied, rustfmt and Rustdoc also passed.

All seven engine identity checks passed. The [fresh case map](combined.jsonl.gz)
matches the [prior map](../roots/combined.jsonl.gz) by program and case.
The Linux run verified 401 source hashes at Tokio `50f229db`, executed
197 unchanged test targets including 33 empty targets, and passed 1,543
of 1,557 named cases. The [same 12 failures and two timeouts](../../compat/tokio/README.md#all-14-differences)
remain. Only the test targets were rerun for this compatibility check.

## Reproduce the study

The shared guest used x86-64 Linux, Rust 1.97.1, LLVM 22.1.6 and locked
Tokio 1.55.0. CPU masks used the first 1, 4 or 8 allowed logical IDs
starting at 0. These are guest CPU IDs with no guarantee of independent
physical cores. Steal ticks cover the guest over each subprocess,
including setup and validation. Zero ticks cannot exclude all interference.
All rows are retained.

Run these commands at the repository root with Python 3.10 or newer.

```sh
python3 -B experiments/one-owner/replay.py
python3 -B experiments/one-owner/parking_model.py
python3 -B -m unittest discover -s experiments/one-owner
```

The default replay checks both full runs, the standalone application
and the compatibility maps. Each full run has 6,084 processes with
548,951,040 results and 42 separate traces. Together with the standalone
study that gives 12,360 timed processes and 1,099,474,944 checked results.
The [second run](rebuild/) uses the same filenames as the table below.
Replay verifies its [file hashes](rebuild/checksums.sha256) and matches
both sets of binary hashes before recomputing the reports.

For new measurements use Linux with
CPUs 0–7, GNU binutils, patch, util-linux, strace and Git history that
includes both runtime commits. Pick an unused directory. The build
checks hashes of the source exports and generates the same client for
every configuration. Use `prepare` instead of `build` to verify just the
source trees.

```sh
d=experiments/one-owner
w=target/one-owner
mkdir -p target
bash "$d/build.sh" "$w" build
python3 -B "$d/replay.py" "$w" --measure --trace
python3 -B "$d/replay.py" "$w"
bash "$d/native.sh" "$w"
python3 -B "$d/native.py" "$w/native"
```

The [compatibility instructions](../../compat/tokio/README.md#how-to-replay)
require a separate checkout of the pinned Tokio sources. To stage just
the tested runtime revision, replace the staging step with the commands
below. Keep the ordinary compatibility runner's results for failed
tests and timeouts.

```sh
mkdir target/one-owner-runtime
git archive 26ab6fb2947576c158a9b78af6d94113630c4893 Cargo.lock Cargo.toml src tests examples |
    tar xf - -C target/one-owner-runtime
python3 -B compat/tokio/stage.py --runtime target/one-owner-runtime --git "$TOKIO_REPO" target/parity
```

The [control programs](plans.py)
account for the following sets. The `*-pairs.csv` reports compare
within each block, record how many pairs improved and give the median
percentage change. A zero denominator leaves the change blank. CPU is
process user plus system time per job. Elapsed time and tail percentiles
are recorded per process. A lower peak, switch count or move count
alone does not imply a faster application.

| Raw data | Paired results | Processes | Question |
| --- | --- | ---: | --- |
| [Requests](requests.csv.gz) | [first](requests-pairs.csv) | 864 | Can a single owner skip choosing a lane? |
| [Requests again](paired-requests.csv.gz) | [second](paired-requests-pairs.csv) | 864 | Does sharing the insertion call change that result? |
| [Submission](post.csv) and [balanced repeat](balanced.csv.gz) | [first](post-pairs.csv) and [repeat](balanced-pairs.csv) | 384 | How much does the producer save alone? |
| [Runtime setups](modes.csv.gz) | [setup](modes-pairs.csv) | 1,152 | Which threads need to run? |
| [Waiting callers](wait.csv.gz) | [wait](wait-pairs.csv) | 192 | Does a local join disturb other callers? |
| [Notification choices](turn.csv.gz) | [turn](turn-pairs.csv) | 1,152 | Which check helps at each request width? |
| [Direct repeat](repeat.csv.gz) | [repeat](repeat-pairs.csv) | 576 | Do the two main builds agree in reversed order? |
| [Long repeat](long.csv.gz) | [long](long-pairs.csv) | 144 | Does p99.9 hold with 32 times the work? |
| [Pool workloads](pool.csv.gz) | [builds](pool-pairs.csv) and [engines](pools.csv) | 756 | What happened on the worker pools? |

For the long repeat, `rustc --edition 2024 -O experiments/one-owner/oracle.rs`
builds an independent [wide arithmetic check](oracle.rs) for the
[expected sum](oracle.csv). All request clients check every indexed
answer after timing. The gated publication and waiting-caller checks
use their own work counts and sums. The waiting-caller client also
checks every result inside the timed loop.
