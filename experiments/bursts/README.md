# When one parent has enough work for the whole pool

The [runtime comparison](RELEASE.md) checks the original cross-host
scheduler and the later driver-context revision against stock Tokio.
It includes separate Linux CPU affinity controls. [Tuning experiments](TUNING.md)
vary the size and timing of transfers and the coordinator interval.

Measured sharing recovered parallelism for costly siblings. It also exposed
a tail problem between independent requests, and a sharp change at 129
children. The [adjacent-width study](BOUNDARIES.md) follows that change
through 129, 257 and 513 children. A [second study](INCREMENTAL.md) checks
the CPU cost when cheap groups cross those boundaries. The
[coordinator drain study](FRESH.md) checks a rarer first-batch delay
with 300 additional paired trials against stock Tokio. The runs here
separate the original sharing change from the fix
for the first request after another group. The [current policy](../../docs/runtime.md)
can differ from both revisions.

The [transfer order study](order/README.md) separates work done by the
producer from work done by its helpers. Nine changes to placement and
wake priority stayed experimental after testing different join orders.

## First comparison

[All Linux medians and paired directions](linux.md) come from
[1,332 processes](linux-wave.csv) on an unrestricted
[eight-vCPU Linux guest](linux-host.txt). The two Unslow builds were
[before](https://github.com/pwrdrvr/unslow/tree/1309075615a233cb477b36f8fd932df78d049a30)
and [after](https://github.com/pwrdrvr/unslow/tree/8fff32ca6002b6f49781bd780ff587fbe5d8bd0c).
The former has identical runtime sources to `1ccb25d`. The latter gives
named idle helpers a finite share of a costly group. The control uses
crates.io Tokio 1.55.0 in the before binary. The comparison uses identical
[benchmark inputs and build options](linux-wave.json).

Each entry below reads **before / after / Tokio** with eight owners and
eight workers. A job is one completed logical operation. CPU includes
user and system time for the entire process in the measurement window.

| Work | CPU ns/job | Thousands of jobs/s | p99 µs | CPU equivalents |
| --- | ---: | ---: | ---: | ---: |
| Nested chain | 528 / 512 / 2866 | 13604 / 14241 / 2757 | 5 / 5 / 23 | 7.3 / 7.2 / 7.9 |
| 32 tiny | 259 / 262 / 915 | 4029 / 3989 / 2075 | 7 / 7 / 17 | 1.0 / 1.0 / 1.9 |
| 32 costly | 19724 / 21690 / 21756 | 53 / 237 / 237 | 621 / 246 / 213 | 1.0 / 5.1 / 5.1 |
| 32 alternating | 9879 / 12587 / 12663 | 105 / 360 / 335 | 317 / 134 / 105 | 1.0 / 4.5 / 4.2 |
| 49 costly | 20022 / 21456 / 21422 | 62 / 249 / 277 | 926 / 398 / 188 | 1.2 / 5.4 / 5.9 |
| 128 medium | 1523 / 1632 / 2347 | 1172 / 1071 / 1517 | 129 / 134 / 75 | 1.8 / 1.7 / 3.6 |
| 128 costly | 19585 / 19958 / 19840 | 101 / 306 / 307 | 1805 / 1687 / 1284 | 2.0 / 6.1 / 6.2 |

- The costly width-32 wave gained 4.5× throughput at 10% more CPU per
  job. The alternating case gained 3.4× at 27% more CPU. Their higher
  occupancy more than paid for the extra work in elapsed time. Neither
  achieved a simultaneous CPU and rate win against the old scheduler.
- In 32 tiny jobs per wave, the median move count stayed at zero. At
  medium cost and width 128, the new code was both slower and more
  CPU-intensive than the old code. A 129th submission could send 64
  children away immediately during the producer poll. With 128, the
  owner could first measure service and recruit seven helpers.
- At budget one with all guest CPUs available, U1 echo used 45,651 ns/job
  versus Tokio's 5,174. Under this placement, separate worker and I/O
  driver threads can run concurrently. See the [affinity comparison](../../evidence/pinned.md)
  for an earlier revision, or [all controls](linux.md) for this build.

## Same comparison on an Apple M2 Max

The [Mac run](m2.md) repeated all 1,332 processes at `1309075` and
`8fff32c` with identical [source inputs](m2-wave.json) and the same
stock Tokio control. See the [raw trials](m2-wave.csv) and
[toolchain and hardware](m2-machine.txt). The M2 Max has eight
performance cores and four efficiency cores. The run used a reserved
window on the shared machine. macOS chose placement.

The table reads **before / after / Tokio** for U1, with eight workers
except where a budget is shown. Tails include ordered collection.

| Work | CPU ns/job | Thousands of jobs/s | p99 µs |
| --- | ---: | ---: | ---: |
| Chain at 1 | 273 / 278 / 356 | 3667 / 3587 / 2808 | 16.3 / 15.6 / 18.0 |
| Chain at 4 | 393 / 382 / 1991 | 8596 / 9256 / 1999 | 7.2 / 8.7 / 35.8 |
| Chain at 8 | 473 / 495 / 3830 | 13978 / 11972 / 2016 | 5.1 / 5.7 / 38.5 |
| 32 costly | 22367 / 27071 / 25909 | 45 / 188 / 220 | 739 / 301 / 162 |
| 32 alternating | 11205 / 14805 / 14217 | 90 / 328 / 318 | 373 / 143 / 115 |
| 128 medium | 1585 / 1590 / 2580 | 1164 / 1142 / 1708 | 142 / 137 / 88 |
| 128 costly | 22943 / 24579 / 24639 | 81 / 259 / 285 | 2059 / 1938 / 478 |
| Echo | 43697 / 43507 / 30810 | 144 / 146 / 144 | 436 / 433 / 361 |

- Both U1 and U4 beat their respective stock control on median CPU
  and throughput in 17 of 21 standard settings. All six pairs agreed
  in 17 settings for U1 and 15 for U4. This count excludes the added
  single-parent stress cases and imposes no latency condition. U1
  chain at eight beat stock in every pair but lost 14% of its median
  throughput against the previous Unslow revision.
- With 32 costly siblings, U1 throughput rose 4.16× and CPU per job
  rose 21%. Dequeues on other workers rose from a median 5.5 to 3,515
  out of 4,096 jobs. System time rose from 2.05 to 10.47 ms and
  switches from 315 to 1,820 per run. At medium cost and width 128,
  exactly half the jobs moved in the median run under both policies.
  Utilization stayed near 1.8 cores. The costly width-128 tail problem
  also reproduced, before the later fixes studied below.
- The [calibration](m2-calibrate.csv) measured 200,001 Mach calls and
  39 switches for 200,000 OS yields, compared with one Mach call in
  the empty control. A single task yielding 200,000 times gave 1 / 3 / 3
  Mach calls for Tokio / U1 / U4. In a separate half-second idle interval
  each pool recorded one switch and 23 / 63 / 63 µs of process CPU.
  Unslow recorded no new polls or coordinator checks during idle.
- In the [blocked-parent probe](m2-rescue.csv), U4 received 100/100
  signals before the 20 ms timeout at each budget, with p99 from 0.96
  to 1.36 ms. U1 did so at 2, 4 and 8. U1 at one and stock Tokio at
  all four budgets received 0/100. This is a deliberate synchronous
  wait inside a poll. A signal can arrive before the parent sleeps.
- [Before](m2-before-native.csv) and [after](m2-after-native.csv)
  disassembly shows the same five `Runnable::run` instruction counts
  and the same 5, 16, 11, 11, 5 inline LSE sites. Both `Lane::push`
  and `Lane::retire` have two LSE sites each. These are static counts
  from linked Arm code. They cannot attribute the measured cost to a
  specific atomic operation. The [release test log](m2-tests.txt)
  contains 55 passes for `8fff32c`.

## Why did the first batch take so long?

The bulk benchmark warms the runtime with one eighth of the work. Its
next external parent arrives on a different owner. That owner can still
be within a one millisecond cooldown from helping the previous parent.
In a run with 4,096 jobs and windows of 128, a single delayed window
contains 3.125% of the jobs. It can dominate p99.

The [diagnostic](lease.py) adds three times relative to each child's own
submission, at body start, body end and ordered collection by the parent.
It records worker identities and aggregates each window **after** freezing
the clocks. The maximum join lag for one child is the maximum of the
individual differences, which can exceed the difference between two
column maxima. The initial, middle and final windows remain distinct.

We varied both the gap between warmup and measurement and the configured
cooldown. The matched change in
[`8ee527d`](https://github.com/pwrdrvr/unslow/tree/8ee527d13ee0926f9bf3de7b4db46e02208e2331)
lets the first poll of a lone external root share a measured group of
new siblings. The guard still applies to migrated parents, wakes and
roots in a buffered group. The [deterministic test](../../src/scheduler/burst/tests.rs)
holds time constant across the four paths.

All entries below are medians over six processes from the
[144-process diagnostic](lease.csv). Times are µs. The original columns
show the maximum for each event in the first window. The final column
uses the same work with the fresh-root change.

| Cooldown | Gap requested | Gap observed | Original workers | Start | End | Joined | Fresh joined |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1000 | 0 | 0 | 2 | 1714 | 1732 | 1753 | 388 |
| 1000 | 500 | 562 | 2 | 1482 | 1500 | 1505 | 414 |
| 1000 | 1250 | 1318 | 8 | 373 | 393 | 400 | 395 |
| 1500 | 1250 | 1313 | 2 | 1331 | 1349 | 1358 | 419 |
| 1500 | 2000 | 2064 | 8 | 378 | 401 | 408 | 407 |

The change in latest **start** shows actual queueing delay. Ordered
collection compounded it. With the default lease and no gap, the
median worst join lag was 1,733 µs. The median of each process's middle
30 window maxima was 355 µs before and 358 µs after.

A [separate 240-process confirmation](confirm.csv) used the original
benchmark with no event instrumentation or inserted gap. At width 128
and high cost, U1 p99 fell from 1,716 to 429 µs, throughput rose from
302 to 333 thousand jobs/s and CPU fell from 20,050 to 19,816 ns/job.
U4 p99 fell from 1,692 to 380 µs. U1 medium-128 CPU increased from
1,677 to 1,841 ns/job and throughput fell from 1,042 to 952 thousand
jobs/s. U1 injection p99.9 increased from 85 to 105 µs. Six pairs
support a targeted diagnosis, with limited precision for unrelated effects.

## Process, system and instruction counts

In the original timing series at eight workers, U1 costly-32 switched
contexts 249 → 1,098 times for the same 4,096 logical jobs. Actual moves
rose from 0 to 3,528. The separate [before](linux-wave-before-calls.csv)
and [after](linux-wave-after-calls.csv) replays observed 280 → 5,253
whole-process futex calls under `strace -f -c`. Tiny-32 stayed at 82.
Tracing can change when workers park and how often locks contend.
The traced ratios cannot estimate the untraced cost. No traced time is
used in the timing series.

The linked [before](linux-wave-before-native.csv) and [after](linux-wave-after-native.csv)
x86-64 binaries each have three explicit `lock` sites and two implicit
memory exchanges in `Lane::push` and three plus one in `Lane::retire`.
The five matched `Runnable::run` bodies retained their respective static
counts. The new `Core::share` and `Core::take_offered` bodies have two
explicit locked sites each and four and three memory exchanges respectively.
The presence of a helper in one binary and inlining in another make
aggregate instruction totals misleading. These are static locations,
including branch alternatives. They do not establish how many atomics
execute or which implement reference counting.

## Method and reproduction

The seven [standard profiles](../../scripts/bench.py) run at budgets 1, 4
and 8. The additional single-client fans run at 4 and 8. Tiny uses 65,536
jobs with 16 arithmetic rounds each, medium uses 65,536 with 1,024 and
costly uses 4,096 with 18,000. Alternating uses 8,192 jobs with 8 rounds
for even indices and 18,000 for odd indices. It uses one generated version
of the same arithmetic function in the workload and untimed result oracle.
All engines run the same application body. Fanout latency includes filling
the window and awaiting joins in submission order.

Each of 74 settings has six fresh-process triples, one of every scheduler
order. The stock engine runs once in each triple with one worker per
budget unit. U1 has the same worker count and U4 has four workers per unit,
normally three parked reserves per owner. Each measurement has an
independent warmup, process usage window, fixed result count and checksum.
The two follow-ups use six pairs per setting, alternating which arm goes
first. No timing rows were removed. Linux guest-wide steal was 99 of
106,029 ticks in the main comparison, 7 of 15,303 in the diagnostic and
23 of 15,734 in the confirmation. These bracket whole processes and all
guest vCPUs. CPU affinity and host isolation were not enforced.

Use a full clone with the revisions above. The scripts export tracked
inputs to new directories under `target/bursts`. Choose unused output
stems. Use the same toolchain for both arms. The trace step requires Linux
and `strace`. Static counts here use GNU `objdump`.

```sh
python3 -B experiments/bursts/run.py --out target/my-waves.csv > my-summary.csv
python3 -B experiments/bursts/trace.py target/my-waves.csv
for v in before after; do
  objdump -d --demangle --no-show-raw-insn \
    target/bursts/my-waves/$v/target/release/examples/compare \
    | python3 -B scripts/inspect_native.py > "$v-native.csv"
done
python3 -B experiments/bursts/lease.py --out target/my-lease.csv
python3 -B experiments/bursts/confirm.py --builds target/bursts/my-lease --out target/my-check.csv
```

Replay the saved rows offline from the repository root.

```sh
python3 -B -m unittest discover -s experiments/bursts
python3 -B experiments/bursts/report.py experiments/bursts/linux-wave.csv | diff - experiments/bursts/linux.md
python3 -B experiments/bursts/report.py experiments/bursts/m2-wave.csv | diff - experiments/bursts/m2.md
python3 -B experiments/bursts/lease.py --summary experiments/bursts/lease.csv
python3 -B experiments/bursts/confirm.py --summary experiments/bursts/confirm.csv
```
