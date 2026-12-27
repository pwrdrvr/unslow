# Moving references between the worker, queue and registry

**Keep ordinary registration.** All four alternatives saved at least
one reference-count update on a particular path. None reliably reduced
end-to-end cost across workloads. A cheaper first wake can mean a more
expensive second suspension.

The [earlier experiment](../README.md) carried the right to finish
suspension into the next dequeue. Here the task finishes suspension
in the same call as its poll. All builds use
[af56442](https://github.com/pwrdrvr/unslow/tree/af564420bda4599733a58326b24287c29e12b94d)
as the base. The patches are research artifacts.

## Two steps in a join

1. A parent waiting for a child returns `Pending`. If no wake has
   arrived, a registry keeps the parent alive, including when detached
   without a stored waker. Normally its first suspension clones the
   worker's `Arc` and the worker drops its reference.
2. The child wakes its parent. A successful idle-to-notified transition
   owes exactly one enqueue. Normally the queue takes a new reference.
   The registry retains its reference until completion.

Each screen compares three separate executables, including a fresh
build of the base. The linked base had the same SHA-256 in both screens.

| Screen | Patch | What moves |
| --- | --- | --- |
| [Wake](wake.csv.gz) | [Once](once.patch) | Under the home queue lock, move the first registered reference to the queue for a home wake. A second registration stays until retirement. |
| Wake | [Every](every.patch) | Move the reference on every eligible home wake. Register again on the next genuine suspension. |
| [Suspend](suspend.csv.gz) | [Park](park.patch) | Reserve the slot under the home lock. On a successful idle transition, move the worker's reference into the slot. A lost race restores the previous key. |
| Suspend | [Both](both.patch) | Combine Park and Once. |

Once uses the high bit of a registry index to identify a second
registration. Each slot occupies more than one byte, so a valid
allocation cannot reach the reserved index range. A wake to a different
owner keeps the ordinary path. A closed queue leaves the registry to
shutdown. Park extends the existing critical section over a compare
and exchange. A remote worker can observe the published idle state
before the slot is filled, but removal and shutdown must take the
same lock. On migration, a separate reference holds the home lane
until the lock is released. None of the patches introduces new unsafe
code. Passing the release tests does not prove all concurrent schedules.

## What we measured

Each screen used 12 adjacent triples per setting, two rounds of
all six permutations. One Linux x86-64 guest had eight vCPUs and Rust
1.97.1. U1 and U4 have one and four physical workers per owner
respectively. `taskset` restricted the whole process to the first 1, 4
or 8 allowed numbered CPUs starting at 0. The work and latency definitions
come from the same [benchmark](../../../examples/compare.rs).
User and system time cover the whole process during the warm-pool run.
All 3,024 processes passed the job and checksum checks. The scripts
retain every trial, including those with guest steal.

[All 168 comparisons](summary.csv) give medians of within-triple
candidate/base ratios. The table shows changes in cost. Negative values
favor the patch. Wall time for fixed work also determines throughput.

| Profile and pool | Patch | CPU/job | Wall | p99 | p99.9 |
| --- | --- | ---: | ---: | ---: | ---: |
| Chain 1 U1 | Once | −2.6% | −2.6% | +0.2% | −0.3% |
| Chain 4 U1 | Once | −7.4% | −7.0% | −5.8% | −4.3% |
| Chain 8 U1 | Once | 0.0% | −4.5% | +1.7% | +6.9% |
| Chain 8 U1 | Every | +5.0% | +8.8% | +11.6% | −4.5% |
| Fanout 8 U4 | Once | +3.6% | +2.5% | +7.4% | +17.9% |
| Fanout 8 U4 | Every | +12.3% | +11.7% | +14.5% | −3.3% |
| Chain 1 U1 | Both | −3.4% | −3.4% | −2.3% | −1.1% |
| Chain 8 U1 | Park | +6.1% | +13.3% | +11.6% | +10.3% |
| Chain 8 U1 | Both | −5.1% | +21.0% | +11.8% | −0.7% |

* Once reduced four-owner U1 chain CPU in 11 of 12 pairs. Its median
  CPU change stayed within ±5% in 35 of 42 settings. For Every, Park
  and Both the counts were 35, 37 and 35.
* In the eight-owner U1 chain comparison, the suspend screen recorded
  stall moves in 0 of 12 base processes, 5 of 12 Park processes and 4
  of 12 Both processes. Short tasks and long-lived clients can be
  sensitive to an early transfer. Those counts do not establish a
  cause of the timing changes.
* A yielding task already owes a wake while running and usually skips
  the path being optimized. Even this control moved substantially.
  Eight-owner U1 yield CPU went up 19.9% on Both. The code layout,
  scheduling and environment all vary. In the wake screen 259 processes
  had positive steal, totaling 1,731 of 123,901 host ticks. The suspend
  screen had 237 such processes and 289 of 120,986 ticks. The host
  counters span whole subprocesses and all guest CPUs.

## Static code and checks

The five linked `Runnable::run` bodies together contained these
instruction sites. Some code inlines into these bodies only in one
build. `Lane::retain` disappeared as a separately selected symbol in
Park and Both. The count of explicit lock prefixes includes many
operations beyond reference counts. It cannot measure how often a
particular atomic instruction executes.

| Linked sample | Instructions | Explicit lock | Memory xchg |
| --- | ---: | ---: | ---: |
| [Base](base-asm.csv) | 2,002 | 48 | 7 |
| [Once](once-asm.csv) | 2,006 | 45 | 7 |
| [Every](every-asm.csv) | 2,002 | 48 | 7 |
| [Park](park-asm.csv) | 2,238 | 60 | 10 |
| [Both](both-asm.csv) | 2,247 | 60 | 10 |

Each patch passed 163 release tests with all features and strict
all-target Clippy. Replay on Python 3.10 or newer from this directory.

```sh
python3 -B -m unittest
python3 -B trial.py | cmp - summary.csv
```

To repeat from the repository root on Linux, use a full clone with
`patch`, `sha256sum`, `taskset` and GNU `objdump`. The helper creates
fresh output directories under `target`. Add `stage` as a final argument
to check the patches and hashes without compiling.

```sh
bash experiments/registration/copies/run.sh wake
bash experiments/registration/copies/run.sh suspend
```
