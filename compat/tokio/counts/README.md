# Reading live task counts while the pool runs

Keep the `Metrics` object and read the live methods on it. Calling
`runtime.metrics()` each time would also collect the more expensive queue
statistics. At eight workers the unchanged Tokio reader used **7.74 ns**
of process CPU per call on Unslow, down from **172.68 ns**. Crates.io
Tokio still led at 1.84 ns. The larger practical benefit was for active
tasks that sample the count while spawning and joining.

This Linux x86-64 study used Rust 1.97.1 on an eight-vCPU shared guest.
It compares Unslow [before](https://github.com/pwrdrvr/unslow/tree/7c3cc1c9907cb40cc25ed0c3711d14ae51a6ff69)
and [after](https://github.com/pwrdrvr/unslow/tree/4c3184275e28175ab7ab2d38bf4dde12d6d5c9ca)
with published Tokio 1.55.0. The worker count equals the owner count.
CPU affinity covered logical CPU IDs zero through workers minus one.
All results include every run. Absolute columns are medians of individual
processes. Changes are medians of paired percentage changes, so dividing
the two absolute columns can give a different answer.

## A retained reader

The [pinned client](../sources.sha256) at `50f229db` runs 12,000 timed
batches of 256 sequential calls on an empty runtime. Each cell has 24
triples, four complete rotations through all six orders. The application
body and its lock stayed fixed. We changed the dependency bound to `tokio`.

| Workers | Stock CPU ns/read | Before | After | Paired CPU | Batch p99 | Batch p99.9 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1.74 | 23.74 | 3.34 | −85.8% | −90.0% | −63.6% |
| 4 | 1.91 | 89.03 | 5.15 | −94.3% | −94.5% | −77.4% |
| 8 | 1.84 | 172.68 | 7.74 | −95.5% | −95.1% | −84.1% |

All 72 before/after pairs improved CPU, elapsed, p99 and p99.9.
The per-owner scan still grows with the number of owners. All 72
after/stock pairs cost more CPU than stock. At eight workers the whole
child process used a median 173.4 → 8.3 ns of user time per call and
1.36 → 1.60 ns of system time. That accounting includes startup and
teardown. The application timer measures the loop separately.

## Sampling during joins

[This application](observer.rs) starts one producer per worker, then
executes exactly 131,072 checked spawn/join pairs in total. Each producer
owns one outstanding child at a time. The timer for each job includes
the optional read, spawn, join and result check. The benchmark verifies
every answer, the sum 8,589,869,056, the sample count, final zero live
tasks and accepted task count. This additional comparison runs only
Unslow, without optional features. Twelve pairs per setting reverse order.

| Workers | Sample frequency | CPU ns/job before → after | CPU | Elapsed | p99 | p99.9 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | never | 250.6 → 251.4 | −0.2% | −0.3% | +1.7% | +5.5% |
| 4 | never | 273.6 → 273.0 | +0.3% | −2.3% | −1.6% | +9.3% |
| 8 | never | 277.3 → 279.8 | +0.7% | −2.3% | −2.9% | −9.3% |
| 1 | every 128 | 243.3 → 245.4 | +1.1% | +1.1% | −4.2% | −1.3% |
| 4 | every 128 | 296.2 → 281.9 | −3.8% | −3.2% | −59.3% | −74.9% |
| 8 | every 128 | 355.9 → 287.7 | −20.2% | −8.9% | −73.4% | −88.5% |
| 1 | every job | 270.9 → 257.4 | −5.7% | −5.7% | −3.5% | −6.4% |
| 4 | every job | 2619.4 → 671.0 | −74.1% | −75.1% | −92.0% | −75.4% |
| 8 | every job | 6388.1 → 939.9 | −85.4% | −86.3% | −94.4% | −85.0% |

At eight workers, sampling every 128 turns lowered CPU, p99 and p99.9
in all 12 pairs. Sampling every job still costs over three times as much
CPU as never reading the count. Prefer occasional reads where possible.
[All 216 windows](observation.csv) include separate interval process user
and system time, switches, polls and moves. [Paired results](observers.csv)
include both directions and the maximum.

## Costs to writers

Three other unchanged `scheduler_counts` selectors time spawns and joins.
They read the count at the end to wait for zero. `forest` uses 12 producers
that each await binary trees of 63 tasks. `wide` uses 12 producers that
each submit 64 children before joining in order. `one` has one such
producer. There are 12,000 waves total, split between producers. The client
checks the results and total spawns including the producers. For these
cases the latency unit is a whole wave. The work unit for CPU and elapsed
is one accepted task.

| Workers | Forest CPU | One CPU | Wide CPU | Wide elapsed | Wide p99 | Wide p99.9 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | +0.2% | −0.3% | −0.8% | −0.7% | +1.3% | −0.3% |
| 4 | −1.7% | +1.5% | −4.7% | −4.6% | −12.1% | +14.6% |
| 8 | −1.1% | +1.1% | −0.6% | +0.8% | +8.9% | +65.1% |

**A tail cost remains possible.** At eight workers `wide` p99.9 rose in
15 of 24 pairs. Changes ranged from −89.5% to +1,913%. At four workers
the CPU change even reversed direction between the two 12-block runs.
We ran another 20 pairs per width with 120,000 waves per launch on the
same executable hashes. At eight the paired CPU, elapsed, p99 and p99.9
changes were +1.1%, +6.3%, +4.0% and +5.3%. The p99.9 rose in 13 of 20
pairs. At four they were −7.2%, −5.8%, −8.7% and −7.7%. We retain the
reader improvement and track eight-worker wide fan-out separately.

The after build already has a large CPU advantage over stock in these
three spawn cases at four and eight workers. Most of it predates this
change. At one worker the after build instead used 3–8% more CPU than
stock. See [all three contrasts](effects.csv) and [the longer run](long.csv).

Host-wide `/proc/stat` showed positive steal ticks in 554 of 864 primary
windows (1,829 of 122,571 ticks), 75 of 80 longer windows (284 of 42,742)
and 13 of 216 active-sampling windows (13 of 5,828). These deltas bracket
each process, including CPU IDs outside its affinity. `unflagged_pct`
includes only pairs with zero recorded steal on both sides and a nonzero
denominator. Short windows can miss contention.

## Why the reader is bounded

Each home counts inbox submissions and local submissions separately.
Each writer already holds its own lock, so it publishes a total with a
release store. Moving work or draining an inbox cannot admit it twice.
Retirement increments the original home's atomic total even if another
worker finished the task. The reader acquires that total before loading
the two admissions. The release sequence of retirement increments carries
the completed tasks' admissions to the reader.

Reading admissions first could count an old permanent sleeper as gone
when a new job arrives and retires during the read. Reading completions
only once at the start can overcount. We check completions again after
the admissions, retry once on change, then lock the queue and inbox in
the established order if both attempts changed. This bounds retries.
A reader may still wait for those locks, and the combined count across
owners is approximate. The getter takes no scheduler action.

The [sequential model](interleave.py) enumerates one permanent sleeper,
two temporary tasks per writer, and all interleavings with one reader.
Both single-check orders return values outside the live range. The
double-check algorithm stays within it across 599 first-attempt, 41,282
retry and 449,734 fallback prefixes. These are model paths, with no
implication about hardware memory ordering or real fallback frequency.
The [runtime tests](../../../tests/live_counts.rs) exercise a suspended
anchor with concurrent external and nested arrivals, inbox publication,
migration, shutdown and simultaneous injectors. A unit test holds both
locks during a stable read. The four integration cases passed 100
consecutive release runs on Linux.

In the linked x86-64 binary, the [earlier getter](before-asm.csv) called
`Core::task_counts`, which acquired two locks per owner. In the
[new getter](after-asm.csv) the first attempt used ordinary loads at
offsets `0x370, 0x360, 0x368, 0x370`. Equality skips to the subtraction.
The second attempt reused the preceding completion load. Only the
fallback reached the two `lock cmpxchg` sites at `0xb8` and `0x338`.
The [stock getter](stock-asm.csv) used indexed loads without the owner
loop. Static instruction counts include padding and slow paths.

## Native Apple silicon check

A separate M2 Max check used the linked [sampling program](observer.rs)
with no optional features on Rust 1.100.1, LLVM 23.1.5, target
`aarch64-apple-darwin`. The [before build](m2-before.csv) used
`7c3cc1c`. The [integrated build](m2-integrated.csv) used `454db4c`,
which also includes coordinator parking. Only the Linux study above
isolates the counter change for timing.

In the earlier binary both public getters call `Core::task_counts`,
which goes through two mutexes per lane. In the integrated binary the
first attempt at `num_alive_tasks` uses four `ldapr` loads at offsets
`0x368, 0x358, 0x360, 0x368` from the same lane pointer. Equality of
the two completion reads branches to arithmetic and the next lane.
The retry uses three more `ldapr` loads, reusing the second completion
value. Only two failed checks take the mutex paths at `0xb8` and
`0x328`. `spawned_tasks_count` uses just the two admission loads.

Both admission sites in the integrated observer use `stlr`. The
increment before the sentinel-key check in `Lane::retire` changes from
`ldadd` to `ldaddl`. This distinction is invisible in the aggregate LSE
column, which reports two sites for each build. The other site is on
a separate path. No callback or task ID is inferred from the opcode.

From the checkout root, use `bash compat/tokio/counts/m2.sh target/m2-counts`
with an existing `target` directory and a new output path. It retains
the full linked disassembly for inspecting branches alongside the two
site tables. Offsets and code layout are build dependent.

## Replay

From the repository root with Python 3.10 or later, verify all 1,160
records and the generated tables offline.

```sh
cd compat/tokio/counts
python3 -B -m unittest
python3 -B interleave.py
python3 -B report.py runs.jsonl.gz | cmp - effects.csv
python3 -B confirm.py confirm.jsonl.gz | cmp - long.csv
python3 -B observe.py observation.csv | cmp - observers.csv
```

For a fresh Linux run use an absolute `TOKIO_REPO` containing the pinned
Git objects. The [builder](build.sh) exports both Unslow revisions,
uses the [application lock](../Cargo.lock), selects `full` and
`--cfg tokio_unstable` for the unchanged client, and inspects linked
instructions with GNU objdump. Use a new output directory. From the root
run the following commands.

```sh
set -euo pipefail
d=compat/tokio/counts
out="$PWD/target/counts"
mkdir -p target
bash "$d/build.sh" "$out" "$TOKIO_REPO"
python3 -B "$d/matrix.py" "$out" 0 24 > "$out/runs.jsonl"
python3 -B "$d/confirm.py" "$out" --run > "$out/confirm.jsonl"
python3 -B "$d/observe.py" "$out" --run > "$out/observation.csv"
python3 -B "$d/report.py" "$out/runs.jsonl" > "$out/effects.csv"
python3 -B "$d/confirm.py" "$out/confirm.jsonl" > "$out/long.csv"
python3 -B "$d/observe.py" "$out/observation.csv" > "$out/observers.csv"
```
