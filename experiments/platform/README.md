# A fixed-work check after peer recovery and submission changes

[bf21eb7](https://github.com/pwrdrvr/unslow/tree/bf21eb79e9729d6decc4035cd8683afb93454c68)
runs the same application as crates.io Tokio 1.55.0 at CPU budgets
of 1, 4 and 8. The runtime and control share a release executable,
job IDs, useful work, checksum oracles and process accounting. The
[host report for Intel Xeon 8488C](INTEL.md) includes losses, the
effect of reserves and a sharp change in latency when one external
producer went from four to eight workers. Results stay separate by
processor, compiler and placement.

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

## What is retained per host

| Inputs | Processes | Purpose |
| --- | ---: | --- |
| `all.csv` | 378 | Open placement, seven profiles, three budgets, three engines and six orders |
| `pinned-1.csv`, `pinned-4.csv`, `pinned-8.csv` | 378 | Same work with physical CPU affinity |
| `changes.csv` | 504 | Both pool sizes, open, alternating AB/BA, `0d27414` against `bf21eb7` |
| `requests.csv` | 414 | One external caller, 23 settings, same two versions plus Tokio, six orders |
| `peers.csv` | 162 | Forced split and negative controls, earlier release, recovery disabled and enabled |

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
python3 -B "$p/audit_runs.py" peers
python3 -B "$p/audit_runs.py" asm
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
