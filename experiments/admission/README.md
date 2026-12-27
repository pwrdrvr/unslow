# When a burst of external submissions should stay together

The expensive case was a loop calling `rt.spawn` from outside the runtime.
A worker could wake, run one short job and park before another submission
came back to it. In one four-worker comparison, **100,000 jobs caused
98,065 voluntary switches** at the median. Giving a producer limited
permission to reuse an inbox that still had pending work reduced that to
3,885. Median CPU per job fell from 9,176 to 1,084 ns.

[Main adopted the measured grouping rule](../../src/scheduler/external.rs)
at `bf21eb7`. These experiments isolate the steps on top of
[d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878).
All were on one eight-vCPU x86-64 Linux guest, AMD, Rust 1.97.1.
Each series uses its own controls. The results do not predict how fast
an arbitrary multi-producer service will be.

## An application change that worked

If all requests are already available, a caller can move the loop issuing
them to the start of the existing `block_on`. The async bodies and ordered
joins stay identical. See the [complete application](requests.rs).
This does not require a queue API, combining the jobs into one future or
waiting for a batch to form. For a live service, do not hold a request
until the next one arrives.

We used 10 waves of 10,000 jobs, four workers, 24 rounds of integer
arithmetic per job. Medians over six processes per setting follow.
The parent observes each result in submission order. The p99 below
includes time behind earlier siblings.

| Executor and submission point | CPU ns/job | Million jobs/s | p99 ms |
| --- | ---: | ---: | ---: |
| Tokio outside | 1,738 | 1.486 | 5.484 |
| Tokio inside | 2,039 | 1.235 | 6.506 |
| Original Unslow outside | 8,681 | 0.234 | 44.883 |
| Original Unslow inside | 1,036 | 1.753 | 5.190 |
| First grouping rule outside | 1,026 | 1.824 | 5.670 |

Moving the loop inside reduced CPU by a paired median of 88.6% in the
original Unslow build. The root can observe the number of submissions
it issues in a single poll. The old policy groups up to 32 at a time once
the root has issued enough work. A long-lived synchronous `enter()` has no
such poll boundary and continues to spread requests round-robin. The
placement and timing of the application change are explicit in
[requests.csv](results/requests.csv).

## Why a single large group failed

The [first patch](external.patch) used a thread-local history of the
previous inbox's pending flag. At least eight positive observations among
the latest 32, including the latest observation, allowed up to 32
consecutive jobs at that owner. Every job was published immediately.
The 10,000-job case used 87.6% less CPU than the old external loop, and
43.5% less than external Tokio. The short-burst tests exposed a problem.
An entire expensive tail could go to one worker.

| Workers | Jobs per wave | Rounds/job | CPU change | Rate change | p99 change |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 32 | 1,024 | +15.7% | −50.5% | +86.9% |
| 8 | 128 | 8,192 | −7.0% | −20.4% | +22.7% |

All six rate and p99 comparisons lost at both widths. In the
[boundary sweep](results/boundaries.csv) the first case again lost
34.1% rate and added 86.0% to p99. The [slower growth rule](ramp.patch)
waited for 32 submissions per owner before allowing even a pair. This
kept small groups spread, but at four workers and width 128 with 24
rounds it cost 17.9% more CPU than the original.

### An independent check on original clients

We ran the three untouched `spawn_many_remote_` Criterion cases at
[50f229db](../../compat/tokio/README.md). The first patch reduced the
estimated median duration of the idle loop from 44.49 to 3.43 ms. All
six pairs were faster. The paired change was −11.3% in busy1, with five
faster pairs, and **+1.7% in busy2**, with all six slower. These are
Criterion durations. The process usage in [the records](results/criterion.jsonl)
also includes benchmark infrastructure and all three cases.

[Five more probes](results/probes.jsonl.gz) cover 240 processes, including
12 workers on eight virtual CPUs. At eight workers `remote` had a paired
median change of −14.3% CPU and −14.6% elapsed. The p99 change was +0.9%
and the p99.9 change −3.1%. Only three of six pairs improved each tail.
These upstream checks belong to the first patch. They cannot establish
the effect of the later rule.

## Start with pairs and grow only while work is pending

The [selected version](pairs.patch) starts with a group cap of two.
Every 16 submissions it derives a new cap from prior requests per owner.
One more job is allowed per four requests per owner, up to the configured
overload threshold or 32. The latest inbox and eight of the last 32
observations must still show pending work. The elapsed-time sample covers
16 submissions. At or above the configured queue delay, 500 µs by default,
it clears history. Entering a runtime or switching pool identity also
resets the hint. A hint contains no task, queue handle or owning runtime
reference. One owner bypasses this history.

Each job still follows the inbox publication protocol. The pending flag
can be stale or reflect another producer. Only the choice of queue depends
on that observation. A wake and a poll remain independent of the next
submission. This policy gives up some initial spread to save repeated
activation and parking.

In the [35-setting growth sweep](results/growth.csv), 28 settings reduced
paired median CPU and 14 reduced CPU in every pair. Two added over 5% CPU.
For four workers the paired median changes were as follows.

| Jobs per wave | Rounds/job | CPU | Rate | p99 | p99.9 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 24 | −87.7% | +637.0% | −88.4% | −88.3% |
| 32 | 1,024 | −19.2% | +31.7% | −30.3% | −30.1% |
| 128 | 24 | −57.7% | +155.2% | −70.3% | −70.1% |
| 128 | 8,192 | −14.8% | +23.1% | −13.6% | −12.3% |
| 129 | 8,192 | −8.2% | +12.0% | −2.1% | +0.5% |
| 130 | 8,192 | +14.9% | −3.8% | +4.6% | +5.5% |
| 512 | 8,192 | +3.8% | −1.4% | −0.8% | +1.2% |
| 513 | 8,192 | +6.1% | −2.7% | +6.8% | +6.0% |

The 10,000-job case reduced process user time 77.6% and system time
94.7%. Median moves went from 14.5 to 80 per 100,000 jobs. Across those
six pairs the activation count fell about 96%. The 130- and 513-job CPU
losses changed direction in a separate series below. A single boundary
measurement is a poor basis for tuning.

## Does an atomic idle bitmap help?

The [bitmap experiment](bit.patch) groups 63 advertised idle bits with
one flag requesting a coordinator notification. Activating a worker clears
both its idle bit and the flag in a single atomic operation. The coordinator
arms each group with a compare-exchange before sleeping. Destination queue
state is still checked under its lock. Idle workers never scan for work.
The experiment replaces one form of cross-owner synchronization with
shared atomic traffic and a new wake protocol.

[The four-arm test](results/index.csv) rotated original, bitmap alone,
pairs alone and both for eight blocks in 20 settings. On four workers
with 10,000 jobs per wave and 24 rounds, bitmap alone reduced paired CPU
5.5% and increased voluntary switches 0.3%. Pairs alone cut CPU 87.4%.
Both cut it 89.6%. Across all 20 settings the bitmap alone reduced median
CPU in 13, increased it by over 5% in three, and never reduced it in all
eight pairs. The combination merits further testing. We left the central
idle bookkeeping in place given the modest additional benefit here and
the untested multi-producer and shutdown interleavings of the replacement.

## Machine code, work and sampling

The [linked instruction counts](sites.py) cover whole functions including
error and cleanup paths. In `requests::owner::run::{closure#0}` the
[original](results/base-asm.csv), [first attempt](results/external-asm.csv),
[ramp](results/ramp-asm.csv) and [pairs](results/pairs-asm.csv) had
717, 800, 846 and 846 instructions. Explicit lock sites were 7, 8, 9 and 9.
All had seven memory exchanges. Lower CPU here came with a larger caller.
Static counts cannot identify how often a path ran or assign an atomic
operation to a specific reference count. The [bitmap](results/bit-asm.csv)
and [combination](results/both-asm.csv) are recorded separately.

Each process warms one eighth of the waves rounded up, then measures
the entire issue and collection loop. It checks every output against
its expected index outside the timed region. The harness checks matched
counts and checksums, ordered percentiles and process usage. Zero-round
jobs check an independent triangular sum. CPU is process user plus system
time. The rates and percentiles are computed per process. Changes above
are medians of within-block percentage changes. Differences between
ratios of medians and medians of ratios can be large.

The first six-arm screen used balanced rotations. The two three-arm sweeps
used all six orders per setting. The four-arm repeat balanced positions
and predecessors. All 2,476 request processes are retained, including
59 windows with at least one guest steal tick. The host counters bracket
the full child lifetime and cover all virtual CPUs. The 12 Criterion
launches and 240 upstream probes are separate.

## Replay and rerun

From the repository root, these reports use only Python's standard library.

```sh
a=experiments/admission
python3 -B "$a/cases.py" "$a/results/requests.csv"
for s in boundaries growth index; do
    python3 -B "$a/cases.py" "$a/results/$s.csv" "--$s"
done
python3 -B "$a/upstream.py" criterion "$a/results/criterion.jsonl"
python3 -B "$a/upstream.py" probes "$a/results/probes.jsonl.gz" --paired
```

On Linux with a fresh output directory, use `build` to compile,
test and inspect the six variants. Use `stage` to inspect sources only. The optional last argument is
the original source tree matching [the inventory](../../compat/tokio/sources.sha256).
Only the two upstream commands need it. Executable hashes for the request
study are in [executables.sha256](results/executables.sha256).

```sh
a=experiments/admission
o=target/external-study
bash experiments/replay.sh admission "$o" build "$TOKIO_SOURCE"
python3 -B "$a/cases.py" "$o/requests.csv" --bin "$o/bin"
for s in boundaries growth index; do
    python3 -B "$a/cases.py" "$o/$s.csv" "--$s" --bin "$o/bin"
done
for s in criterion probes; do
    python3 -B "$a/upstream.py" "$s" "$o/$s.jsonl" --bin "$o/bin" --source "$TOKIO_SOURCE"
done
```
