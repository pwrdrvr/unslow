# A fixed-work check after peer recovery and submission changes

[bf21eb7](https://github.com/pwrdrvr/unslow/tree/bf21eb79e9729d6decc4035cd8683afb93454c68)
runs the same application as crates.io Tokio 1.55.0 at CPU budgets
of 1, 4 and 8. The runtime and control share a release executable,
job IDs, useful work, checksum oracles and process accounting. The
[host report for Intel Xeon 8488C](INTEL.md) includes losses, the
effect of reserves and a sharp change in latency when one external
producer went from four to eight workers. [Graviton3](ARM.md) kept
roughly the same injection rate at both widths. It also had a clear
eight-owner yield win for U4 over U1 on pinned cores. Results stay
separate by processor, compiler and placement. [AMD EPYC 9R14](AMD.md)
also kept injection throughput near its four-core level and adds a
paired check of nine earlier application profiles.

## How to read the results

* **U1** uses one worker per budget unit. **U4** provisions four workers
  per unit and a 25% busy target. They have the same ordinary owner count.
  Idle workers park. Calling the latter a CPU cap would be incorrect.
  The caller, coordinator, optional reactor and any overlapping polls
  also consume CPU. Open placement allows the entire guest. Pinned
  placement limits the entire process to the first hardware thread on
  each of the selected physical cores.
* The pre-existing [verdict](../../scripts/results.py) first checks for
  losses. More than 5% extra CPU per useful job, more than 5% lower
  throughput, more than 5% higher p99 or more than 10% higher p99.9
  makes a loss. A win requires at least 5% lower CPU and 5% higher
  throughput within those latency limits. **Other** includes small changes
  and tradeoffs. Six runs do not establish statistical equivalence.
* The primary ratios divide the medians of six fresh process observations
  per arm. The six possible orders balance position and predecessor. The
  detail report also shows within-trial ratio medians, ranges, how many
  individual pairs give the same verdict and how often removing one whole
  order preserves that verdict. No run is removed from the main estimates.
* Each binary warms up with one eighth of the work. The measured region
  includes creating the clients, producing work, collecting all results
  and, for echo, setting up and tearing down the sockets. The clock stops
  before verification, sorting and pool teardown. Process user plus system
  time covers all threads. OS usage snapshots bracket the wall timer.
  The host ticks span the whole child and all guest CPUs. A voluntary
  switch count does not directly measure syscalls.
* Latency is a per-process percentile of completed jobs. The fanout and
  injection clients join in order. An early slow child affects when a
  later result can be observed. Chain has two spawn edges per useful job.
  Echo is a checked round trip. See [the work loop](../../examples/shared/work.rs).
  An Unslow move is counted at dequeue away from the prior placement.
  Cross-thread edges and changes on resumption are application counters.
  They measure different events.

## Which results held on all three machines?

[The verifier](consistency.py) aligns the two placements, seven jobs,
three CPU budgets and three engine comparisons across **2,268 original
processes**. It computes the existing verdict separately on each host.
These counts describe agreement across the three machines we used.
An architecture, its memory system, the guest and the host scheduler
all changed together.

Each row has 21 settings. **CPU and rate** counts any simultaneous
improvement in both medians on all three hosts. **Win**, **other** and
**loss** require the same verdict on all three, and **mixed** means
the verdict differed. The last two columns restrict common wins to
those that survive dropping each of the six complete orderings in turn
or clear the limits in every individual pair on each machine.

| Placement | Comparison | CPU and rate | Win | Other | Loss | Mixed | Wins after omissions | All 18 pairs win |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pinned | U1 vs Tokio | 11 | 8 | 1 | 6 | 6 | 7 | 5 |
| Pinned | U4 vs Tokio | 12 | 9 | 1 | 9 | 2 | 9 | 8 |
| Pinned | U4 vs U1 | 2 | 0 | 10 | 2 | 9 | 0 | 0 |
| Open | U1 vs Tokio | 12 | 10 | 1 | 5 | 5 | 10 | 8 |
| Open | U4 vs Tokio | 12 | 9 | 1 | 5 | 6 | 9 | 8 |
| Open | U4 vs U1 | 0 | 0 | 9 | 0 | 12 | 0 | 0 |

Both Unslow configurations beat Tokio in all 18 pairs on pinned chain
at four and eight cores, fanout at eight, yield at eight and injection
at one. Both lost all 18 pairs for single-core fanout, eight-core skew,
and echo at one and four. The additional workers earned their clearest
benefit in the separate blocked-poll test.

Three differences are worth retaining. Percentages below give change
in CPU per job and change in rate, respectively, using the two medians
on each host. Pinned placement applies throughout.

| Application | Comparison | Intel | AMD | Graviton3 |
| --- | --- | --- | --- | --- |
| Compute, 4 | U1 vs Tokio | −39%, +24% | −17%, +14% | −27%, −22% |
| Injection, 8 | U1 vs Tokio | +30%, −17% | −48%, +42% | −45%, +21% |
| Yield, 8 | U4 vs U1 | +16%, +2% | −3%, +6% | −16%, +24% |

Four-core compute favored U1 on the two x86 guests in aggregate,
but only three of six Intel and four of six AMD pairs met all the
limits. The Graviton3 result for U4 vs U1 on eight-core yield cleared
them six times. The Intel injection loss also held in every pair.
Neither result justifies dispatch by CPU model alone.

## What is retained per host

| Inputs | Processes | Purpose |
| --- | ---: | --- |
| `all.csv` | 378 | Open placement, seven profiles, three budgets, three engines and six orders |
| `pinned-1.csv`, `pinned-4.csv`, `pinned-8.csv` | 378 | Same work with physical CPU affinity |
| `changes.csv` | 504 | Both pool sizes, open, alternating AB/BA, `0d27414` against `bf21eb7` |
| `requests.csv` | 414 | One external caller, 23 settings, same two versions plus Tokio, six orders |
| `peers.csv` | 162 | Forced split and negative controls, earlier release, recovery disabled and enabled |

AMD and Graviton3 each have the 432 width and 144 interval control launches
described below. Their replay checks all input counts, masks, order and
the width control's default binary hash against the main run. AMD adds
432 [regression lab processes](AMD.md#earlier-regression-lab-against-this-release)
comparing d5813d4 and bf21eb7 with the same application sources.

A process can produce several lane rows in `peers.csv`. Count its usage
once. The direct release contrast includes all code changes between the
two commits. The off/on arms isolate the recovery switch on one revision.
[Requests](../admission/README.md) measure submission outside the async
root. The main injection profile submits from inside. The two workloads
exercise different admission rules.

`rescue.csv` contains 100 measured rounds per configuration, with two warmup
rounds. A parent parks inside a poll immediately after submitting one
child. Success means the parent received its notification before a 20 ms
receive timeout. The child measures from immediately before submission
to its own start. These are different tests. Success alone cannot prove
the parent had already slept. No task is preempted. Pools are reused
across rounds and the order of the three engines is fixed.

`calibrate.csv` separates 200,000 cooperative yields, OS yields and
an empty loop, followed by half-second idle windows. These are diagnostic
controls. The three disassembly files count sites in linked code using
[inspect_native.py](../../scripts/inspect_native.py). Generic and native
builds are matched by complete symbol name. The previous release has
its own symbol set. The native binary is for static comparison only.

## Replay

From the repository root, using Python 3.10 or newer, the following commands
check the complete matrices, prescribed order, counts, checksum, worker
budgets, switches, CPU arithmetic and movement totals. Each also verifies
the separate request and reply series.

```sh
p=experiments/platform
python3 -B "$p/test_replay.py"
python3 -B "$p/audit_runs.py"
python3 -B "$p/audit_runs.py" details
python3 -B "$p/consistency.py"
python3 -B "$p/lab.py" "$p/results/amd/revisions.jsonl"
python3 -B "$p/audit_runs.py" peers
python3 -B "$p/audit_runs.py" asm
python3 -B "$p/audit_runs.py" injection
d=$p/results/intel
python3 -B experiments/peers/recovery.py root "$d/changes.csv"
python3 -B experiments/admission/cases.py --platform "$d/requests.csv"
```

For a fresh Linux run, use a full clone, a clean target directory, a
dedicated host with at least eight available physical cores, and GNU
binutils. The runner [at 7f43ac7](https://github.com/pwrdrvr/unslow/blob/7f43ac7b6494731d02f3188e42fee92e90880fa7/experiments/platform/run.sh)
exports both source versions with Git, verifies that the original examples,
manifests and lockfile match and uses separate build directories.
`stage` alone prepares the sources for inspection. Use `primary` on a
fresh directory to stage, compile and run. Copy results between stages
on an interruptible host.

```sh
set -e
# Use a fresh clone so this does not disturb an existing checkout
git switch --detach 7f43ac7b6494731d02f3188e42fee92e90880fa7
export CARGO_BUILD_JOBS=8
for step in primary affinity changes admission peers native; do
    bash experiments/platform/run.sh "$step"
done
ls target/native-results
```

## A separate test of burst width

The Intel eight-worker result motivated a [width test](waves.py).
A second executable changes just the cap on groups within a root poll
from 32 to 16. Both builds keep the same overload threshold, external
policy and caller. Each process submits 65,536 jobs, each doing 32 rounds.
The final partial group is included. This test uses a smaller job count
than the main root matrix and compares U1 only with stock and the cap
control.

On a separate eight-vCPU Linux x86-64 guest, Rust 1.97.1, the
[432-process pilot](results/pilot/waves.csv) did **not** reproduce Intel's
large eight-worker delay at width 128. The default p99 was 69 µs.
With the smaller cap, paired p99 fell 36% at eight but rose 19% at four.
At width 160 and eight workers it rose 36%. There were 199 steal ticks
out of 14,977 guest ticks, affecting 123 processes. Retain this as a
sensitivity check. There is no general case for halving the cap.

```sh
python3 -B experiments/platform/waves.py experiments/platform/results/pilot/waves.csv
# To collect a new width test, use a fresh clone of main on a dedicated Linux host
bash experiments/platform/waves.sh
```

## Does injection follow the sampling interval?

In the pinned eight-worker Intel U1 rows with width 128, the 1,024
nonoverlapping waves averaged 278–331 µs each across six processes.
At four workers the range was 45–58 µs. For every batch export the
eight-worker runs recorded 16.28 actual moves, dividing the sums.
The overload threshold is 32. The coordinator can move half a queue
after seeing overload, but some transfers can be larger than 16.
Counts cannot tell whether a particular owner was already delayed
before it gave up work.

[The interval control](intervals.sh) keeps all 131,072 jobs and varies
only two public builder settings. Changing the sampling interval
changes when an active coordinator checks. Changing the threshold
also changes how soon an ungrouped caller begins grouping. Each
six-process block contains every combination. Each combination runs
once in each position and follows every other combination once across
the six blocks. The replay reports median process means for elapsed
µs per wave, median child observation percentiles, total work and
movement counters, and within-block ratio changes against 32 and 250 µs.
The residual is moves minus 16 times batches. A zero residual does
not prove that every batch moved exactly 16 tasks.

On the separate [eight-vCPU pilot](results/pilot/intervals.csv), U1 at
eight workers and threshold 32 averaged 64, 46 and 54 µs per wave at
100, 250 and 500 µs respectively. At threshold 64 the corresponding
figures were 64, 54 and 62 µs. There was no consistent tracking of the
interval, and the large Intel wait did not appear here. The guest
recorded 255 steal ticks over 8,507 total ticks, affecting 101 of 144
processes. These observations leave the cause on Intel open.

```sh
python3 -B experiments/platform/intervals.py experiments/platform/results/pilot/intervals.csv
# For a new dedicated Linux run
bash experiments/platform/intervals.sh
```
