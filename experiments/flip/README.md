# Two-bank queue experiment

**Recommendation** — Reject the custom queue. Retain the one-owner timestamp control as evidence for investigating clock reads. The queue still requires an exclusive claim and publication for every access, with additional unsafe code and a separate contention protocol.

## What changed

The three builds use the same comparison example from `0ca8cab42c03c88b25b5904520e7644afab4b333`. The patches in this directory apply independently to that source revision.

* **base** uses the original mutex and unconditional enqueue timestamps.
* **clock** changes only the timestamp and its optional representation. A single owner has no second destination for an age-based split. Reserves still rely on observation of stalled poll progress. With multiple owners, each enqueue continues to read the clock.
* **bank** combines the clock control with a two-bank queue, an atomic generation, cache-line alignment and shortcuts for owner indices. It includes the original registry and hot slot under the claim. The coordinator can detach a whole eligible bank by swapping deques, or gather a prefix of at most 256 entries. It republishes the source generation before delivering the detached batch. The destination stays claimed during delivery.

This experiment does not evaluate the accuracy or performance of coordinator epochs in place of enqueue timestamps across multiple owners. The bank variant is a bundle of changes. Its difference from clock cannot all be attributed to the bank swap.

## What the measurements show

On one owner with one worker, chain CPU fell from 726.9 to 615.7 ns/job with bank. Clock alone reached 596.4. The same comparison on fanout was 430.2, 355.3 and 353.9 ns/job. In these cases there was no possible transfer. On two owners the bank result varied by profile and worker count. The median CPU cost rose by 22% for compute on unslow1 and 23% for echo on unslow4. On skew with two owners and unslow1, CPU fell by 10% and throughput rose by 12%. Treat those differences cautiously. Even the two-owner chain baseline ranged from 779 to 1,256 ns/job on unslow1. There are only five trials per cell, with no CPU pinning or isolation. No general speedup is established.

Each CPU column reports median process CPU ns/job. Throughput (million jobs/s) and p99 latency (µs) show base → bank, each summarized independently. All rows, including clock throughput, p999, switches and movements, are in [bank.csv](bank.csv).

| Profile | Owners | Engine | Base CPU | Clock CPU | Bank CPU | Mjob/s | p99 µs |
|---|---:|---|---:|---:|---:|---:|---:|
| chain | 1 | unslow1 | 726.9 | 596.4 | 615.7 | 1.376 → 1.623 | 37.4 → 33.6 |
| chain | 1 | unslow4 | 774.6 | 658.1 | 657.6 | 1.323 → 1.555 | 38.0 → 36.7 |
| chain | 2 | unslow1 | 1162.5 | 1162.8 | 1148.5 | 1.661 → 1.726 | 33.9 → 31.2 |
| chain | 2 | unslow4 | 1101.2 | 1123.2 | 1004.7 | 1.763 → 1.931 | 30.0 → 27.2 |
| compute | 1 | unslow1 | 1957.4 | 1805.0 | 1787.6 | 0.511 → 0.559 | 75.4 → 66.9 |
| compute | 1 | unslow4 | 2001.5 | 1843.7 | 1870.1 | 0.510 → 0.547 | 75.4 → 69.6 |
| compute | 2 | unslow1 | 1954.5 | 2449.7 | 2387.7 | 0.811 → 0.812 | 53.3 → 51.4 |
| compute | 2 | unslow4 | 2027.2 | 2021.8 | 2001.4 | 0.966 → 0.969 | 44.5 → 45.1 |
| fanout | 1 | unslow1 | 430.2 | 353.9 | 355.3 | 2.325 → 2.815 | 259.1 → 231.4 |
| fanout | 1 | unslow4 | 422.2 | 356.0 | 357.7 | 2.395 → 2.856 | 264.4 → 223.8 |
| fanout | 2 | unslow1 | 461.7 | 555.3 | 464.5 | 4.076 → 4.040 | 171.3 → 163.8 |
| fanout | 2 | unslow4 | 534.1 | 452.6 | 514.5 | 3.438 → 3.829 | 195.7 → 160.2 |
| yield | 1 | unslow1 | 176.8 | 154.5 | 161.9 | 5.656 → 6.178 | 18.0 → 17.6 |
| yield | 1 | unslow4 | 180.2 | 165.9 | 157.2 | 5.680 → 6.538 | 17.8 → 15.2 |
| yield | 2 | unslow1 | 201.3 | 356.9 | 200.0 | 9.024 → 6.015 | 12.6 → 14.3 |
| yield | 2 | unslow4 | 200.2 | 198.4 | 195.2 | 9.854 → 10.066 | 12.1 → 11.5 |
| skew | 1 | unslow1 | 1660.6 | 1628.8 | 1586.5 | 0.602 → 0.630 | 786.9 → 769.3 |
| skew | 1 | unslow4 | 1726.2 | 1671.5 | 1679.5 | 0.593 → 0.609 | 798.0 → 785.6 |
| skew | 2 | unslow1 | 1940.7 | 1736.8 | 1743.8 | 0.605 → 0.677 | 800.9 → 782.6 |
| skew | 2 | unslow4 | 1708.3 | 1787.0 | 1713.2 | 0.652 → 0.687 | 789.3 → 783.3 |
| inject | 1 | unslow1 | 684.3 | 563.1 | 650.5 | 2.691 → 2.842 | 39.0 → 37.6 |
| inject | 1 | unslow4 | 646.3 | 533.9 | 574.6 | 2.500 → 3.098 | 38.6 → 36.1 |
| inject | 2 | unslow1 | 1314.1 | 1475.8 | 1285.4 | 1.136 → 1.387 | 122.0 → 129.3 |
| inject | 2 | unslow4 | 671.5 | 727.0 | 707.2 | 2.583 → 2.446 | 86.6 → 102.6 |
| echo | 1 | unslow1 | 12713.3 | 12241.8 | 14166.3 | 0.108 → 0.096 | 803.7 → 912.9 |
| echo | 1 | unslow4 | 14368.3 | 15074.5 | 13305.5 | 0.091 → 0.094 | 1063.8 → 1027.5 |
| echo | 2 | unslow1 | 12825.0 | 14272.3 | 13053.3 | 0.140 → 0.134 | 762.0 → 722.7 |
| echo | 2 | unslow4 | 14015.5 | 14107.2 | 17172.9 | 0.121 → 0.112 | 864.3 → 928.6 |

## Method

One two-vCPU Linux x86-64 environment, Rust 1.97.1, release profile, locked dependencies, Tokio feature. For each trial the driver iterates over all seven unscaled profiles in `scripts/bench.py`, owner counts 1 and 2, then unslow1 and unslow4. The engine suffix is the number of physical threads per owner. The order of the three binaries rotates with trial, profile, owner count and engine. Each invocation starts a fresh process and warms up before measuring the fixed job count. The shared example freezes timing and process counters before recomputing every expected result and sorting latencies. The driver checks dimensions, worker counts and a common checksum per profile. All 420 final rows matched. CPU is process user plus system time divided by completed useful jobs. Throughput uses elapsed wall time. Polls, moves and scheduler counters are measured outcomes.

[flip.csv](flip.csv) and [flip2.csv](flip2.csv) retain the earlier three-trial screens, each comprising 168 rows with its own base measurements. The first used a fetch-or claim and kept both queues claimed through delivery. The second used a compare-exchange, aligned lanes, worker index shortcuts and bounded same-lane contention retries, still holding both claims. These exploratory builds were superseded. Their rows are excluded from the table. The CSV files preserve trial order, with line endings normalized to LF.

## Safety and progress

* The current handle is claimed with an acquire read-modify-write that observes HELD clear. Only a live lease may dereference the queue's UnsafeCell. Publication swaps out the HELD state with release ordering. A stale generation alone grants no access, even after wrap. Only the driver dequeues. A superseded worker can finish its poll and publish work using a fresh claim.
* The producer writes an ordinary VecDeque with exclusive access. The two banks share one claim, including for foreign enqueues. Both banks and the hot slot contribute to depth, age and shutdown. An older nonempty bank cannot be recycled. FIFO turns drain it before newer writes. An enqueue publishes before returning, with no lease held across a user poll, including when only one child was spawned.
* Only the coordinator initiates a flip after measuring pressure, delay or stalled progress and checking cooldown. Cross-lane transfers recheck the source. The destination claim serializes delivery against shutdown. The worker park operation publishes under the condition-variable gate. Notifiers acquire the same gate. A separate wait bit and condition variable cover contention. The short retry loop only contends for the requested lane. Idle workers have no timer or steal loop.
* The remaining risk is the custom synchronization. Future code must preserve exclusive construction, guard lifetimes, the gate ordering, and the requirement that Queue remains Send and Sync. A preempted claim holder can delay others. Contention wakeups may wake multiple threads. The tests give empirical evidence only. No exhaustive interleaving check, Miri or sanitizer run was performed.

## Checks

The final bank build passed default tests, all-feature debug and release tests, formatting and Clippy with warnings denied. The seven release scheduling tests also passed 100 consecutive runs. The clock control passed the all-feature debug suite with the additional scheduling tests.

* A child escaped a blocked parent by both reserve and cross-owner rescue. An externally woken task also escaped. With every worker blocked the child remained visible in the queued gauge until release.
* The added tests in [tests.patch](tests.patch) exercise a resumed old driver publishing a sibling while its replacement is blocked, and 900 children across successive capped batches. The latter checks every ID exactly once on another worker before releasing the parent.
* Existing tests exercised delay and overload with one split during cooldown, idle workers and coordinator staying parked, dormant future cancellation and detachment, stale wakers, shutdown during a poll, wake coalescing and panic handling.

In the optimized x86-64 disassembly of `Lane::push`, base executes a locked compare-exchange followed by a memory exchange on unlock. Bank also executes a locked compare-exchange to acquire and a memory exchange to release. Its stride comparison and unsigned branch skip the indirect call to `Instant::now` for a single owner. The relocation target was verified against the symbol table. The flip preserves the cost of two atomic operations on the hot path.

## Reproduction

Run from the repository root with the base commit available locally. Use a fresh `.build/flip` directory. The [replay driver](check.py) preserves the measured trial loop and rotation. It was reformatted after collection to use a repository-relative build directory and explicit validation errors. The complete replay recipe was not rerun after packaging. The trial argument is followed by binary names in rotation order. The commands below build in a disposable copy and keep the caller's source unchanged.

```sh
set -eu
mkdir -p .build
mkdir .build/flip
mkdir .build/flip/repo
d="$PWD/.build/flip"
e="$PWD/experiments/flip"
git archive 0ca8cab | tar -x -C "$d/repo"
cp "$d/repo/src/scheduler.rs" "$d/original.rs"
(
    cd "$d/repo"
    patch -p1 < "$e/tests.patch"
    for v in base clock bank; do
        cp "$d/original.rs" src/scheduler.rs
        if [ "$v" != base ]; then patch -p1 < "$e/$v.patch"; fi
        cargo build --locked --release --features tokio --example compare
        cp target/release/examples/compare "$d/$v"
        cargo test --locked --all-features
    done
    cargo test --locked
    cargo test --locked --release --all-features
    cargo fmt --check
    cargo clippy --locked --all-targets --all-features -- -D warnings
    exe=$(find target/release/deps -executable -name 'scheduling-*' | head -1)
    for i in $(seq 1 100); do timeout 10 "$exe" -q; done
)
python3 "$e/check.py" 5 base clock bank
for v in base bank; do
    objdump -dC --no-show-raw-insn "$d/$v" | sed -n '/^0.* <<unslow::scheduler::Lane>::push>:/,/^$/p'
    nm -C "$d/$v" | grep -F 'Instant>::now'
    readelf -rW "$d/$v"
done
```
