# Does the locality win survive the scheduling changes?

The newer executor still ran nested chains faster with less process CPU on
four and eight CPUs. At one CPU that advantage disappeared. Sharing helps
a parent with many costly children finish sooner. It can also add work,
especially for alternating costs. Socket echo remains expensive.

This comparison uses the [original cross-host baseline](https://github.com/pwrdrvr/unslow/tree/3a56fa565421b0c417a5ead5ee0b8b5f592a6f90),
[Unslow with scoped entry and the driver bridge](https://github.com/pwrdrvr/unslow/tree/5ac68ac41cb508f8886e7cc4dbc556df8305876f)
and crates.io Tokio 1.55.0. The two Unslow versions span multiple changes.
A difference between them cannot be attributed to any single change.
The optional driver batching setting is off throughout.

## Give each process the same CPUs

The [378 pinned runs](comparison-pinned.csv) use one executable built
from `5ac68ac`. All threads inherit the same Linux CPU mask, including
the coordinator, any reserve workers and the optional I/O driver. For
budget N, U1 has N workers, U4 has 4N workers and normally N queue owners.
Tokio has N workers. All process CPU figures include user and system time.
Values below are medians of six orders for **Tokio / U1 / U4**.

| Nested chain | CPU ns/job | Million jobs/s | p99 µs | Context switches |
| --- | ---: | ---: | ---: | ---: |
| 1 CPU | 417 / 426 / 444 | 2.40 / 2.35 / 2.25 | 27.5 / 27.0 / 39.2 | 67 / 64.5 / 820 |
| 4 CPUs | 1643 / 459 / 497 | 2.55 / 8.54 / 7.32 | 33.5 / 12.1 / 13.1 | 78.5 / 214.5 / 222.5 |
| 8 CPUs | 3211 / 649 / 540 | 2.32 / 9.73 / 10.01 | 35.6 / 8.7 / 6.5 | 580 / 171 / 168.5 |

See [all 63 medians](comparison-pinned.md) for system time, moves and p99.9.
Both Unslow pools improved median CPU and throughput over Tokio in 15 of
21 settings. With the latency margins below, U1 recorded 11 wins, 7 losses
and 3 other results. U4 recorded 10, 9 and 2. More physical workers
helped the blocked-parent case below but gave inconsistent ordinary gains.

- System time alone cannot explain the chain result. At four CPUs U1 and
  Tokio both used about 9.5 system ns/job. At eight CPUs the difference
  was 23 system ns/job out of a total CPU difference of 2,562 ns/job.
- With one CPU, U1 fanout was 11% faster but p99 was 83% higher. U1
  echo used 9,112 CPU ns/job versus 5,399 for Tokio. Even at eight CPUs,
  where U1 echo improved throughput, p99.9 rose from 458 to 1,252 µs.
- At four CPUs the longer compute chain used 32% less CPU on U1, but
  throughput fell 19%. Eight-CPU external injection also saved CPU while
  losing 14% throughput. Lower CPU per job can coexist with unused cores.

## Compare old and new scheduling directly

The [1,908 unrestricted runs](comparison.csv) use the same eight-vCPU
[Linux AMD guest](comparison-host.txt) without CPU affinity. Only the number
of normal queue owners is limited. Each triple compares both Unslow builds
with Tokio in the older binary. The [manifest](comparison.json) records
the source and binary hashes. All three executed the same inputs and
per-index result checks. Each single-parent fanout case includes creating
the window and observing joins in submission order.

The table reads **original / newer / Tokio** for U1 with eight workers.

| Work | CPU ns/job | Thousands of jobs/s | p99 µs |
| --- | ---: | ---: | ---: |
| Chain | 564 / 503 / 3145 | 12093 / 14463 / 2491 | 6.2 / 5.3 / 30.1 |
| 32 costly | 19819 / 22435 / 22505 | 53 / 241 / 212 | 618 / 173 / 289 |
| 32 alternating | 10454 / 13572 / 13144 | 100 / 335 / 281 | 335 / 135 / 279 |
| 128 tiny | 391 / 285 / 667 | 2931 / 3677 / 2514 | 61 / 46 / 63 |
| 128 medium | 1785 / 1845 / 2364 | 1001 / 953 / 1276 | 174 / 205 / 146 |
| 128 costly | 20585 / 20853 / 20285 | 94 / 321 / 333 | 1877 / 412 / 452 |
| 129 costly | 20457 / 20763 / 20613 | 98 / 321 / 320 | 1794 / 498 / 626 |
| 513 costly | 20262 / 19749 / 19671 | 202 / 345 / 377 | 3790 / 1524 / 1305 |

- For tiny 128 the newer pool cut moves from 32,768 to a median 442 and
  switches from 1,094 to 78. At medium cost the same width still used
  only 1.8 CPU equivalents. [Four transfer experiments](TUNING.md)
  investigated which changes could improve this.
- With 128 and 129 costly children, the newer pool reached nearly the
  same throughput at both widths. At 129 it sent about 3,604 of 4,096
  jobs to other workers. Throughput rose 3.26× against the older version,
  at a 1.5% CPU cost. With 32 alternating children, the CPU cost rose
  30% despite a 3.35× throughput gain.
- Single-budget U1 echo used 49,732 CPU ns/job versus 6,252 for Tokio
  with unrestricted placement. The one-CPU mask above narrowed that gap.
  See the [separate batching study](../echo/README.md) for an opt-in
  improvement and its timer cost.
- This guest experienced 3,830 steal ticks out of 169,318 (2.26%).
  The highest six-process fraction was 17.1% for the older U1 in
  eight-worker echo. The pinned series saw 161 of 29,451 (0.55%).
  These guest-wide counters cover whole subprocesses and all virtual
  CPUs. No trials were dropped. Use the full paired counts when
  interpreting small differences.

The [complete report](comparison.md) gives both pool sizes, all tails,
system and user time, and same-trial directions. The first count below
requires both lower median CPU and higher median throughput. The next
requires both in all six pairs. The last column gives priority to a loss
if CPU rises over 5%, throughput falls over 5%, p99 rises over 5% or
p99.9 rises over 10%. A win needs at least 5% less CPU and 5% higher
throughput. Other includes mixed or small improvements. These descriptive
thresholds are sensitive to guest noise.

| Comparison | Settings | Both by median | Both all six | Wins / losses / other |
| --- | ---: | ---: | ---: | ---: |
| U1 vs Tokio, standard | 21 | 16 | 9 | 11 / 7 / 3 |
| U4 vs Tokio, standard | 21 | 15 | 10 | 11 / 8 / 2 |
| U1 vs Tokio, stress | 32 | 10 | 4 | 5 / 20 / 7 |
| U4 vs Tokio, stress | 32 | 9 | 6 | 6 / 21 / 5 |
| U1 vs original U1, all | 53 | 21 | 2 | 6 / 25 / 22 |
| U4 vs original U4, all | 53 | 19 | 2 | 5 / 32 / 16 |

## Blocked polls, idle time and instruction checks

In the [blocked-parent probe](comparison-rescue.csv), a parent spawns
one child and synchronously waits on its channel with a 20 ms timeout.
All pools ran 100 measured rounds after two warmups. U4 received the
signal in time in every round at budgets 1, 2, 4 and 8. Its child start
p99 ranged from 0.91 to 1.30 ms. U1 also succeeded every time above
one worker. With one worker U1 could never run the child in time.
Stock Tokio recorded 0/100 at each budget on this particular schedule.

[Constraining the whole process to one virtual CPU](comparison-rescue-one-cpu.csv)
preserved those success counts. U4 with a budget of one had child start
p99 of 1.33 ms and 100 reserve handoffs. The extra threads can therefore
provide progress while sharing one CPU. Arrival of a signal before timeout
does not prove the parent slept, or bound future delays. Blocking every
worker can still prevent progress. In the [idle check](comparison-calibrate.csv)
each pool switched once in half a second. Tokio, U1 and U4 used 99, 80 and
75 µs of process CPU respectively. Unslow recorded no new polls or checks.

The [original](comparison-before-calls.csv) and [new](comparison-after-calls.csv)
whole-process `strace` replays showed U1 futex calls for tiny 128 falling
from 4,453 to 159. For costly 128 they rose from 691 to 1,368. Tracing can
change parking behavior. No traced latency or CPU times enter the tables.
The [older](comparison-before-native.csv) and [newer](comparison-after-native.csv)
linked x86-64 binaries each showed three explicit locked instruction
sites and two memory exchanges in `Lane::push`, and three plus one
in `Lane::retire`. The newer `Core::distribute` had two plus four. These
are static sites across paths, including cold branches.

## Reproduce

Use Linux with eight available CPUs numbered 0 through 7, Git history
containing both commits, Rust, Python 3.10+, GNU binutils and `strace`.
Use a fresh output name and build directory. Run from the project root.

```sh
mkdir -p target/results
python3 -B experiments/bursts/comparison.py --out target/results/recheck.csv > target/results/recheck.md
python3 -B experiments/bursts/comparison.py --trace target/results/recheck.csv
for v in before after; do
  objdump -d --demangle --no-show-raw-insn target/bursts/recheck/$v/target/release/examples/compare \
    | python3 -B scripts/inspect_native.py > target/results/recheck-$v-native.csv
done
bin=target/bursts/recheck/after/target/release/examples
for n in 1 4 8; do
  taskset -c "0-$((n-1))" python3 -B scripts/bench.py --cpus "$n" --repeat 6 \
    --binary "$bin/compare" --out "target/results/recheck-pin-$n.csv"
done
(
  cd target/bursts/recheck/after
  CARGO_TARGET_DIR="$PWD/target" cargo build --release --locked --features tokio --example rescue --example calibrate
)
"$bin/calibrate"
"$bin/rescue" 100
taskset -c 0 "$bin/rescue" 100
```

[Release verification](comparison-tests.txt) used a clean export of `5ac68ac`,
including the optional drivers, a separate application using the Cargo
alias, the minimum supported Rust version check, and debug and release
suites. The [application probe](../../regression/applications/axum/README.md)
and [progress suite](../../regression/tests/progress.rs) were subsequently
published at `009aa5e` against those runtime sources.

Replay the checked-in measurements without compiling the Rust examples.

```sh
python3 -B experiments/bursts/comparison.py --summary experiments/bursts/comparison.csv | diff - experiments/bursts/comparison.md
python3 -B scripts/bench.py --summary experiments/bursts/comparison-pinned.csv --repeat 6 --scale 1 --cpus 1 4 8
python3 -B -W error -m unittest discover -s experiments/bursts
```
