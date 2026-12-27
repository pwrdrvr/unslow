# Does a stall rescue leave the helper overloaded?

**It can. Keep the existing policy for now.** Returning part of a rescued
batch to its original owner evened out poll counts in one experiment. It
didn't give a reliable reduction in process CPU and elapsed time in clean
builds. A run with two copies of the exact same baseline shows how far
the results can drift.

## How we found the imbalance

The [fixed-work comparison](../platform/README.md) on three processors
showed occasional long runs of 32 independent chains with four owners.
The two slow AMD U1 trials each moved seven tasks for a stall in one
batch. Neither recorded a child starting on a different thread, and just
one continuation changed threads in each process. A client can move once
and do all remaining work in its new location. A low count of thread
changes can miss a poor distribution of work.

We repeated the [same application](../../examples/shared/work.rs) at
[af56442](https://github.com/pwrdrvr/unslow/tree/af564420bda4599733a58326b24287c29e12b94d).
A [measurement patch](threshold.patch) reads per-worker polls, busy time
and parks from the two metrics snapshots outside the timed region. The
workload contains no forced stalls. The coordinator observes that a poll
has not returned. It cannot tell whether the OS descheduled the thread.

In four of 18 U1 chain trials at the default 500 µs stall threshold, one
batch accounted for seven moves. Three of those look alike after scaling
the four poll counts to a total of 32. Trial numbers here start at zero.

| Threshold | Trial | Poll shares scaled to 32 | Stall moves / batches | Average cores | Wall ms |
| --- | ---: | --- | ---: | ---: | ---: |
| 500 µs | 0 | 5.27 / 8 / 8 / 10.73 | 7 / 1 | 3.34 | 55.24 |
| 500 µs | 3 | 1 / 8 / 15 / 8 | 7 / 1 | 2.16 | 63.35 |
| 500 µs | 6 | 15 / 1 / 8 / 8 | 7 / 1 | 2.28 | 68.34 |
| 500 µs | 11 | 15 / 1 / 8 / 8 | 7 / 1 | 2.40 | 73.14 |
| 50 µs | 0 | 1 / 1 / 1 / 29 | 21 / 3 | 1.15 | 124.14 |

All five had zero guest steal ticks and zero cross-thread child starts.
The numbers are consistent with a transfer of seven long-lived clients
per rescue. A poll count alone cannot identify the clients, tell us when
they moved or assign a cost to each poll. The guest counters cover the
whole subprocess on all virtual CPUs. A busy interval can include time
blocked or off CPU.

Across all six U1 settings, raising the threshold from 500 µs to 20 ms
reduced the number of runs with stall moves from 30 to zero out of 108.
Four still showed unequal load by the criterion below. A 20 ms threshold
also delays [real blocked-parent rescues](../rescue/README.md). We kept
the default.

## Returning a batch

The [candidate patch](candidate.patch) records a rescue of at least two
tasks onto a busy helper. If the original owner resumes and is lightly
loaded, the coordinator can return a single batch after the cooldown.
It requires two observations, progress at both ends, a sustained queue
difference and enough helper polls to cycle through the queue even with
hot continuations. It tries both queue locks and rechecks the conditions.
A fresh activation, unrelated transfer, outside submission, external
wake or reserve takeover invalidates the relevant history.

The coordinator tracks at most one outstanding donation per source.
Consecutive rescues into one helper can retain several donors. A return
consumes that donor's record. No sleeping worker looks for work. The
tasks selected for return come from the helper's current FIFO and can
include unrelated work. This is a tradeoff against locality. The added
`recovery_moves` metric is a **subset** of `overload_moves`, counted
when a worker dequeues a moved task.

### Instrumented trials

Each row compares modes of a single executable. The workload, hashes,
placement and runtime version are fixed within that row. The counts give
processes where the busiest owner's polls exceeded 125% of an equal
share. We sum physical worker `i` into owner `i % owners`. U1 has one
worker per owner. U4 has four per owner at the same CPU budget. The
[full summary](summary.csv) includes U4, 150% and 200% thresholds, CPU,
elapsed, p99, p99.9, switches, steal and the worst observed imbalance.

| U1 study | Processes per mode | Disabled | Enabled | Alternative |
| --- | ---: | ---: | ---: | ---: |
| [Idle](idle.patch), split to available idle capacity | 216 | 37 | 12 | — |
| [Directed](directed.patch), revisit the latest donor | 216 | 34 | 26 | — |
| [Sampled](sampled.patch), use coordinator observations | 216 | 41 | 24 | 27 |
| [Multiple](multiple.patch), retain several donors per helper | 216 | 32 | 22 | 18 |
| Long, same multiple-donor program with eight times the work | 108 | 18 | 9 | 5 |

Modes 0 and 1 disable and enable that study's policy. Mode 2, where
present, also accepts an original owner that has since gone idle. At
eight owners on the longer chain, the strict and idle-allowed versions
reduced aggregate elapsed by 13.3% and 15.1%. CPU changed by +0.3% and
−4.4%. On four-owner yield, elapsed rose 6.1% and 3.3%. The idle option
risks acting on an unrelated later workload. Only the strict multiple
donor version went to the separate-build comparison.

### Clean builds and a repeat control

We removed all trial flags and measurement changes. Both executables ran
the unmodified `compare` program. In [1,008 processes](pairs.csv.gz),
33 of the 42 settings had median paired CPU changes within ±5%. We
then ran the [1,188-process repeat](triples.csv.gz), with the same
baseline binary occupying two of three slots. The duplicate allows a
direct check of run-to-run variation. Every label occupied every
position equally often. The repeat covers ten selected settings and
two longer chains. It is a follow-up on the same guest.

| U1 case | First CPU / wall | Repeat vs base | Repeat vs duplicate |
| --- | ---: | ---: | ---: |
| Chain 4 | −6.1% / −6.9% | −2.3% / −0.9% | −0.1% / −1.5% |
| Chain 8 | +6.6% / −0.3% | +3.1% / +2.9% | +2.0% / +5.2% |
| Compute 8 | +2.1% / −23.4% | +0.1% / −0.7% | +0.6% / +1.2% |
| Inject 8 | +3.1% / +8.0% | −1.1% / −5.9% | −3.7% / −6.0% |
| Chain 4, 8× work | — | −1.4% / −3.5% | −2.0% / −5.3% |
| Chain 8, 8× work | — | +5.8% / −5.4% | +1.7% / −6.6% |

These are medians of candidate/control ratios within blocks. Long chain
at eight owners illustrates why the totals matter. The two baseline
labels differed by 10.7% in total elapsed. The candidate's total
elapsed changed **+4.0%** against one and **−6.1%** against the other.
Eight-owner skew p99 got 20.4% and 13.9% worse against the two labels.
[First comparison](primary.csv) · [All three repeat contrasts](controls.csv).
Each `sum_` value is a ratio of sums over equal-size processes. Summing
per-process percentiles does not produce a pooled percentile.

## Machine code and kernel activity

The [before](before-asm.csv) and [after](after-asm.csv) linked samples
matched on all counted instruction categories for 29 named bodies.
Only `Core::new` changed length, from 627 to 630 instructions. This
sample misses inlined and unselected code, including coordinator work.
It cannot count executed paths or identify inline reference-count updates.

We replayed 12 matching argument sets under `strace` separately. Total
calls went from [10,867](before-calls.csv) to [11,108](after-calls.csv),
including 2,162 and 2,417 futex calls. Neither run issued `sched_yield`.
The traces include the shell wrapper, affinity setup, runtime startup,
warmup, verification and shutdown. Tracing changes timing. The timed
series uses process user and system time and context switches directly.

## Reproduce

All raw launches came from an eight-vCPU Linux x86-64 guest with Rust
1.97.1. The process mask was CPU 0 through budget minus one. A mask
does not guarantee exclusive hardware. We retained every launch and
measured machine-wide steal around each subprocess. No timing from the
traces enters these summaries.

From a full clone, run the offline checks with Python 3.10 or newer.

```sh
cd experiments/balance
python3 -B -m unittest
python3 -B study.py | cmp - summary.csv
python3 -B compare.py pairs.csv.gz | cmp - primary.csv
python3 -B compare.py triples.csv.gz --triples | cmp - controls.csv
```

To collect on Linux, run these commands from the repository root with
`taskset`, `patch`, `sha256sum`, `objdump` and optionally `strace`.
Each script creates fresh directories under `target`. Pass `stage` as
the last argument to assemble and verify the sources only.

```sh
for study in threshold idle directed sampled multiple long
do
    bash experiments/balance/run.sh "$study"
done
bash experiments/balance/builds.sh
```

The six phase archives are [threshold](threshold.jsonl.gz),
[idle](idle.jsonl.gz), [directed](directed.jsonl.gz),
[sampled](sampled.jsonl.gz), [multiple](multiple.jsonl.gz) and
[long](long.jsonl.gz). The archived clean builds used the following
SHA-256 digests. Paths and toolchain differences can change local
binaries.

```text
c9c4d5bc010863595c0b9e37b9c25b26218503f8f72fcf29dc617939aa62901b  before
54b8fc4211b4243daaf2a9c0099fa30d4aa18b8beecc60abb011d71bab41690a  after
```
