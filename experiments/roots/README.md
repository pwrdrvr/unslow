# Spreading expensive tasks submitted by a caller

**Keep grouping for small tasks.** If a pool's `block_on` future directly
submits many independent, expensive jobs, try
`.block_on_batching(false)`. It changes which owner initially receives
each submission. Your async code and the rule for whether a worker can
move a batch stay the same.

On a shared Linux guest with eight owners and 128 jobs per wave, turning
off grouping made 18,000-round calculations finish 17.5% sooner at 3.3%
lower CPU per job. With just 32 rounds it cost **9.35 times** the CPU per job. Even at
120,000 rounds there was no clear elapsed gain at eight owners.
Measure your own distribution of task sizes and your latency objective.

[Task costs](#the-same-job-at-different-costs) · [Socket and CPU](#a-socket-read-and-24-independent-calculations)
· [Default behavior](#repeat-with-an-unchanged-client) · [Reproduce](#reproduction)

```rust
let runtime = unslow::Builder::new_multi_thread()
    .worker_threads(8)
    .block_on_batching(false)
    .build()?;
```

The [implementation](../../src/context.rs) decides when it installs the
caller context. With grouping off, each direct spawn takes the next
owner ticket. Another producer can take an intervening ticket. Every job is
published immediately in both modes. Nested spawns still go to their
parent's owner. A task can be moved before it runs.

| Setting in data | `overload_threshold` | `block_on_batching` |
| --- | ---: | --- |
| `base` (defaults) | 32 | true |
| `spread` | 32 | false |
| `threshold` | 16 | true |
| `both` | 16 | false |

The overload threshold serves two purposes by default. It permits a
coordinator split, and also determines when a `block_on` poll starts
grouping. After that many spawns, the remaining jobs take consecutive
groups of up to the smaller of 32 and the threshold. The following poll
also starts in that mode. An intervening poll without enough submissions
resets the hint. Two 24-job waves can share a poll when all their
intervening joins are immediately ready. The width of a wave alone
does not determine the number of spawns in one poll.

## The same job at different costs

The [original client](../../examples/shared/work.rs) submits a window
of independent tasks from the caller, consumes all handles in submission
order, then starts the next window. Its per-job clock includes waiting
behind earlier handles. For each line below, we use six matched pairs
of `spread` versus `base` from the [cost sweep](cost_pairs.csv), all at **width 128**.
Numbers are medians of within-block percentage changes. Negative means
less time or fewer switches. U1 uses one physical worker per owner.
U4 at four owners uses 16 physical workers and the same four-owner budget.

| Rounds | Jobs per process | Owners | Pool | CPU/job | Elapsed | p99 | p99.9 | Switches |
| ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 32 | 131,072 | 4 | U1 | +797% | +592% | +668% | +403% | +2,690% |
| 1,024 | 65,536 | 4 | U1 | +106% | +115% | +185% | −3% | +182% |
| 18,000 | 6,912 | 4 | U1 | +1.6% | −15.6% | −19.6% | −17.9% | −7.5% |
| 18,000 | 6,912 | 4 | U4 | +2.3% | −16.2% | −25.3% | −20.2% | −4.2% |
| 18,000 | 6,912 | 8 | U1 | −3.3% | −17.5% | −16.7% | −16.7% | −34.6% |
| 18,000 | 6,912 | 12 | U1 | +0.0% | −31.5% | −25.0% | −12.0% | −6.7% |
| 120,000 | 1,536 | 4 | U1 | −0.5% | −5.0% | −7.6% | −6.5% | +29.2% |
| 120,000 | 1,536 | 8 | U1 | −0.7% | +0.4% | −8.9% | −6.9% | −35.6% |

At width 128 and 18,000 rounds, elapsed fell in 23 of 24 pairs and p99
in 21. CPU per job fell in 11. Median tasks dequeued away from their
placed driver at eight owners fell from 83.5 to 2.5 per process.
A narrower wave changes the outcome. At width 24 with 18,000 rounds
and eight owners, elapsed rose in three pairs and fell in three.
At 12 owners that narrower wave had 10.5% higher median paired elapsed.

These are results against Unslow's defaults. At four owners and 18,000
rounds per job, the default U1 wave of 128 took 21.1% longer than
crates.io Tokio 1.55.0. With `spread` it still took 4.2% longer. At 32
rounds, grouping beat stock by 42.2% on elapsed and 63.3% on CPU/job,
while spreading lost on both. All three comparisons used the same
arithmetic, answer checks, job counts and width. At eight owners and
18,000 rounds the shortfall against stock was larger. Elapsed increased
97.5% with grouping at 32 and 67.0% with spreading. The corresponding
median process CPU utilization was 3.4 and 4.0 cores versus 6.5 for
stock. See [the additional stock comparisons](stock_pairs.csv).

The result also depended on the width. At eight
owners and 18,000 rounds, keeping grouping on and lowering the threshold
to 16 reduced elapsed by 39.0% at width 128 compared to the default, but
increased it by 61.3% at width 24. With the threshold held at 16, turning
grouping off raised elapsed 29.1% for the wider wave and saved 37.4% for
the narrower one. A different width can change how groups line up with
the available workers.

## What the system counters show

In the separate [initial panel](root_pairs.csv), the four-owner U1
128-wide, 32-round test used 7.55 times as much CPU per job with
`spread`. Across six untraced processes per mode the median user time
went from 76.5 to 250.5 ms and system time from 18.7 to 425.6 ms.
Median switches rose from 4,591 to 127,436. Elapsed and p99 were higher
in all six pairs despite fewer moves in every pair.

One separate `strace -f -c` replay per combination recorded 22,292
futex calls for this grouped case and 305,102 for spreading. The
[15 replays](calls.csv) check work and binary identity. They cover the
whole process, including warmup and validation. We discard traced times.
Tracing can change how quickly owners drain their queues and how often
they park. Do not use those call ratios as untraced rates.

In the two original linked executables, [the reference](reference-asm.csv)
and [the configurable client](root_compare-asm.csv) have equal counts
for all 30 matched scheduler and task bodies after normalizing the
client crate name. They contain 7,093 instructions, 104 explicit lock
prefixes and 34 memory exchange sites each. These are static counts in
selected bodies. They cannot tell us how often a lock was taken or
how many operations were reference count updates.

## A socket read and 24 independent calculations

We held the executable and the application fixed. We used the
[original wait program](../../compat/tokio/readiness/README.md#unchanged-application)
with two extra builder arguments. The program posts an armed read and a
burst of 12 short and 12 long jobs. The CPU jobs are submitted either by
a worker or by the caller in `block_on`. Read time runs from the write
stamp until read completion. Whole-wave time runs from the start of the
wave to the later of read completion and the last CPU job. The scheduled
arrival can precede both. These are different answers to a latency
question.

The same four choices ran twice at each position across eight blocks.
Each process ran 960 waves, 480 per origin. All 30,720 reads and 737,280
jobs are included. Here each time is a median of eight process
percentiles in µs, and the count is out of 3,840 reads. Twelve workers
shared eight vCPUs. This part compares Unslow settings only.

| Origin | Setting | Read p50 | Read p99 | Read >1 ms | Whole wave p50 | Whole wave p99 | From due time p99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Caller | base | 1,162 | 2,632 | 2,078 | 1,775 | 3,474 | 3,826 |
| Caller | spread | 1,182 | 2,456 | 2,201 | 1,858 | 3,723 | 4,127 |
| Caller | threshold | 642 | 2,183 | 1,382 | 2,505 | 4,389 | 5,042 |
| Caller | both | 1,203 | 2,620 | 2,437 | 1,900 | 3,708 | 4,107 |
| Worker | base | 1,313 | 4,355 | 2,556 | 3,916 | 6,313 | 6,621 |
| Worker | spread | 1,337 | 4,625 | 2,615 | 3,950 | 6,488 | 6,774 |
| Worker | threshold | 701 | 2,365 | 1,702 | 2,052 | 4,934 | 5,344 |
| Worker | both | 730 | 2,560 | 1,754 | 2,144 | 5,091 | 5,472 |

### Why submission order matters

At the default threshold of 32, a fresh poll issuing 24 jobs fits
entirely within the round-robin prefix. Lowering the threshold to 16
can expose a worker's queue to earlier balancing, but also puts the last
eight caller submissions on one owner. With short jobs first, those
eight are long. The [ticket tests](../../tests/root_placement.rs)
isolate that effect with coordinator transfers out of the way. These
measurements include all normal transfers.

Holding the threshold at 16 and turning off grouping lowered caller
whole-wave p50 and p99 in **all eight pairs**. Median paired changes
were −30.6% and −18.4%. From the scheduled arrival, p99 fell in seven
pairs. The same setting increased read p50 in **all eight** and read
p99 in five. For short jobs submitted first, whole-wave p50 fell 44.4%
while read p50 rose 432%. For shuffled jobs those changes were −22.8%
and +62.6%. With long jobs first the changes were +1.6% and +0.3%,
with mixed signs.

Direct worker submissions do not consult the caller's grouping flag.
At 16, worker-origin whole-wave p50 changed +2.2%, lower in three
pairs. Comparing `both` to `base` instead changed worker-origin
whole-wave p50 by −46.1% and read p99 by −50.1%. That comparison also
changes the worker threshold.

Process CPU covers both origins. At 16, disabling grouping changed
user time by +1.8%, system time by +4.3% and total CPU by +1.5%.
Voluntary switches fell 5.3% while involuntary switches increased
104%. The settings had different guest contention. Steal accounted
for 2.0–2.8% of host ticks per setting across the eight blocks. Five
waves exceeded the 10.4 ms period with `threshold` and one with
`spread`. None exceeded two periods.

[Process values](waves/processes.csv) · [Due times, overruns and CPU](waves/peaks.csv)
· [Pairwise changes by order](waves/breakdown.csv) · [All metrics](waves/summary.csv)
· [Per-wave data](waves/times) · [Launch records](waves/log.jsonl)

## What the checks cover

All runs used shared Linux x86-64, Rust 1.97.1 and default guest affinity
on eight vCPUs. A four-owner setting does not restrict the host to four
CPUs. Steal ticks cover the entire guest over the subprocess lifetime.
They were 2.16% in the initial panel, 1.37% in the cost sweep and 1.38%
in the default follow-up. We kept every row, including short runs, high
contention and sign changes.

* The [initial panel](roots.csv.gz) includes all seven
  [standard workloads](../../scripts/bench.py) on U1 at 1, 4 and 8
  owners, supplemental widths at 4, 8 and 12 and a subset on U4.
  Forty settings × six orders × six choices gave 1,440 processes and
  223,543,296 checked jobs.
* The [cost sweep](costs.csv.gz) crossed 24 and 128 jobs per wave with
  32, 1,024, 18,000 and 120,000 rounds at four pool settings. All
  1,152 processes completed 59,056,128 checked jobs. Each client
  verifies every answer after timing. A separate [wide arithmetic
  implementation](oracle.rs) calculated [expected sums](oracle.csv)
  for the four costs. Longer jobs use fewer repetitions. Compare
  like workloads across runtime settings within each row.
* Within each six-way block the four configurable choices run the same
  executable. `reference` runs the unchanged example from
  [454db4c](https://github.com/pwrdrvr/unslow/tree/454db4c549ca49aea7d9b50f2525a300585a02ea)
  and `stock` runs its Tokio mode. Each appears once in each position,
  and each ordered pair of choices appears once as neighbors in the six
  orders. The reported effect is the median of the six individual ratios.
  It need not equal the ratio of medians. The CSVs include counts of pairs
  in each direction. When a denominator is zero the ratio is blank.
* [Raw counters](roots.csv.gz) and [paired changes](root_pairs.csv) include process
  CPU, elapsed, throughput, switch and tail changes. CPU per useful job
  is user plus system time divided by the fixed result count. The
  in-process window includes launching and collecting the work and
  excludes warmup, answer validation, sorting and pool destruction.
  Counts of busy cores include the submitting thread and any coordinator.

### Repeat with an unchanged client

The first panel showed a potential default regression. Eight-owner U1
fanout elapsed increased 12.3% and was higher in all six pairs. The new
client read two environment variables during setup. To separate changes
to the client from changes to the runtime, we ran another 12 blocks on
12 settings with both clients and two launches of the original binary.

The [576 processes](defaults.csv.gz) checked 110,886,912 jobs.
`default` and `reference` compile byte-identical example sources
against the new and old libraries. `repeat` is exactly the reference
binary and `base` is the configurable client at default settings.
Each choice appeared three times in each position.

The fanout slowdown did **not** repeat. With the unchanged client, elapsed
against the two reference launches changed −4.9% and +0.9%, with 8 and 6
of 12 pairs faster respectively. CPU/job changed −0.5% and −0.7%.
The configurable client against `reference` changed −2.6% on elapsed.
The eight-owner light, width-24 job still varied substantially. Elapsed
changed −3.5% against one launch and +25.0% against its repeat. The
[full control data](default_pairs.csv) do not establish equivalence.
The [linked instruction counts](unmodified-asm.csv) also match the
original 30 bodies for this unchanged client.

### Runtime checks

[75b9eb5](https://github.com/pwrdrvr/unslow/tree/75b9eb50f691c14e3b0e651ffc093d03fe2234c2)
passed 143 default tests, 144 with `rt`, 173 with `tokio` and 183 with
all features in debug and release. With `--cfg tokio_unstable`, 197
passed. The three placement tests and nine coordinator tests each passed
100 release repetitions. Both feature configurations passed strict Clippy,
as did all features with unstable diagnostics. The
[runtime source hashes](runtime.sha256) cover the release, including
the added placement tests.

All seven placement and identity probes passed. The [new test log](combined.jsonl.gz)
matches the [previous release](../coordinator/combined.jsonl.gz) by
package, target, case name and outcome. Of 1,557 cases across 197 programs,
1,543 passed, 12 failed assertions and two timed out. See the
[14 differences](../../compat/tokio/README.md#all-14-differences).
The timing clients are separate from these compatibility tests.

## Reproduction

Use Python 3.11+ with its standard library. From the Unslow repository
root, replay the studies without building Rust.

```sh
set -eu
d=$PWD/experiments/roots
python3 -B "$d/root_wait.py" "$d/waves"
python3 -B "$d/compare_roots.py"
python3 -B "$d/compare_roots.py" --costs
python3 -B "$d/defaults.py"
python3 -B "$d/audit.py"
python3 -B "$d/calls.py" "$d"
python3 -B -m unittest discover -s "$d" -p 'test_*.py'
```

To run new measurements on Linux, set `TOKIO_REPO` to a repository
containing `50f229db936b630c423c5fb2b7facf7d5772fe31`. The setup checks
the pinned [401 source hashes](../../compat/tokio/sources.sha256).
It generates new files beside copies of the original programs.
[The generator](setup.py) refuses unexpected input hashes and checks
that deleting the two builder arguments gives the original bytes.
To run only the fixed-work benchmarks, pass `--compare-only` in place
of the Tokio repository argument to `build.sh` and omit the `root_wait.py`
line. See [the compatibility suite](../../compat/tokio/README.md#how-to-replay)
for the separate run of unchanged tests. Use the runtime from `$w/runtime`
in that command and a fresh output directory.

Use an empty output path, a full Unslow Git history, GNU binutils and
Rust. The published results used Rust 1.97.1, Linux x86-64 and a shared
eight-vCPU guest with default affinity. Each block runs sequentially.
Twelve owners on this guest are oversubscribed. The last step also
requires `strace`.

```sh
set -eu
d=$PWD/experiments/roots
w=$PWD/target/root-study
mkdir -p target
bash "$d/build.sh" "$w" "$TOKIO_REPO"
python3 -B "$d/root_wait.py" "$w/waves" --binary "$w/root_wait" --write --upstream "$w/tree/source"
for i in 0 1 2 3 4 5; do
    python3 -B "$d/compare_roots.py" "$w" --block "$i"
done
python3 -B "$d/compare_roots.py" "$w" --write
for i in 0 1 2 3 4 5; do
    python3 -B "$d/compare_roots.py" "$w" --costs --block "$i"
done
python3 -B "$d/compare_roots.py" "$w" --costs --write
python3 -B "$d/defaults.py" "$w" --run
python3 -B "$d/calls.py" "$w" --trace
(cd "$w" && sha256sum -c binaries.sha256)
```

The binaries for the socket, direct submission and unmodified reference
workloads were built in separate Cargo target directories. Within a study,
executable hashes and work counts must match on every invocation. Binary
hashes can change with the compiler and build directory. The
[original workload](../../compat/tokio/readiness/README.md#what-the-original-application-measures)
describes the time stamps. Giving `root_wait.py` a verified source with
`--upstream` also checks the seed plan and read repoll and CPU completion
percentiles against the original parser.
