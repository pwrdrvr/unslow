# A matched performance gate for the original Tokio clients

This records the original run. The [af56442 repeat](dec27/PERFORMANCE.md)
retains these decisions and compares both runs setting by setting.

**Unslow passes the chain efficiency goal at four and twelve workers.
It fails the cross-workload gate.** A service needs to match its own
workload before choosing a scheduler. The same build shows large
savings on short, nested jobs, costly idle-worker notifications and
a serious tail risk when two communicating tasks end up on different
owners.

This is the unchanged application comparison at Unslow
[d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878)
against crates.io Tokio 1.55.0. Each arm runs the same pinned Rust
programs from `perf/mt-regression-suite` at `50f229db`. Only the dependency
behind the application name `tokio` changes. [Compatibility and
identity](README.md) cover who polls each class of task. The
[library's own benchmark](../../evidence/compatibility/README.md)
varies the reserve count and serves a different purpose.

[All settings](TABLES.md) · [Bounds for every metric](results/gate.csv)
· [Process cost and movement of the slowest pairs](results/accounting.csv)
· [Application and binary identities](results/links.jsonl.gz)

## Which settings cleared the limits?

| Suite | All gains | Inside both limits | Other within limits | Open | At least one regression |
| --- | ---: | ---: | ---: | ---: | ---: |
| 32 scheduler cases × four widths | 12 | 1 | 11 | 69 | 35 |
| Seven Criterion estimates at four workers | 3 | 0 | 1 | 2 | 1 |
| Eight HTTP configurations × three widths | 0 | 0 | 0 | 7 | 17 |

Across 763 **individual metrics**, 345 met the upper bound, 108
regressed and 310 were inconclusive. Of the 345, 166 established a
gain. The upstream decision program returned failure even with all
four chain goals established. Of the 763 paired medians, 219 exceeded
their allowed cost. A median above the limit alone does not establish
a regression across launches.

Among the 128 scheduler settings, **34 lowered both timed CPU and
elapsed cost by at least 5% across all six pairs**. Two still failed a
different metric. Fifteen others had at least one open result. The most
consistent group included cancellation and tree workloads at 2, 4 and
12 workers, mutex at 1, 2 and 4, tiny at 4, and watchdog at 1 and 2.
Every metric cleared its improvement target for those 12 settings.
Only `single` at one worker kept every interval entirely inside the
two-sided tolerance band. Open results cannot establish parity.

### Selected unchanged workloads

Medians of matched percentage changes in cost are shown below. Smaller
values favor Unslow. Wall is elapsed time per completed operation. All
metrics count in the verdict, including p50 and secondary tails. Consult
the [complete table](TABLES.md) for the remaining settings.

| Probe | Workers | CPU | Wall | p99 | p99.9 | What limits the claim |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Chain | 1 | +24.7% | +24.7% | −2.8% | +11.5% | Confirmed p50 loss |
| Chain | 2 | −62.3% | −49.3% | −82.1% | −45.2% | Confirmed p50 loss |
| Chain | 4 | −65.2% | −52.6% | −84.5% | −49.3% | p50 open |
| Chain | 12 | −66.7% | −54.1% | −86.2% | −51.2% | All upper bounds met |
| Tree | 4 | −81.9% | −64.8% | −68.0% | −64.0% | All gains |
| Mutex | 4 | −83.2% | −73.8% | −72.8% | −61.7% | All gains |
| Single | 4 | +2.8% | +10.5% | +318.9% | +214.6% | Both tails and wall regressed |
| TCP | 1 | +117.7% | +63.3% | +59.3% | +64.1% | All five costs regressed |
| Lanes | 12 | +183.3% | +896.9% | +807.9% | +148.5% | CPU, wall and p50 regressed. The tails vary widely |

The six 12-worker lane runs include fast completions and a much slower
last pair. In the Unslow samples the median slowest finish was 1,252 ms,
against 108 ms for the next slowest. At 12 workers this guest has fewer
vCPUs than workers. The [forced split](../../experiments/peers/README.md)
reproduces persistent cross-thread traffic, including a control that
defeats a proposed fix. It cannot identify the exact cause of each
unmodified run.

### Where the CPU went

The four-worker chain win required **only one polling worker**.
All 18,000,048 recorded Unslow worker polls across the six launches
were on one worker within each launch. Mean CPU consumption in a launch
was typically 1.05 cores. The CPU probe with independent jobs shows
another way to go faster. From one to four workers its median rate
rose from 23.8 to 88.7 thousand jobs/s on Tokio and from 23.9 to 89.2
thousand on Unslow. The [replay check](test_accounting.py) verifies
the chain placement and CPU rates from the retained worker counters.
Those counters exclude the calling thread and any separate I/O driver.

The table separates the timed CPU clock inside the application from
whole-process user and system time. Numbers are independent medians
over six processes. Whole-process windows include setup and teardown.
They need not sum to the reported timed CPU.

| Work | Scheduler | Timed CPU ns/op | Ops/s | User ms | System ms | Voluntary switches |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Chain, 4 workers | Tokio | 2,482 | 579,428 | 841 | 655 | 117,626 |
| | Unslow | 901 | 1,168,996 | 529 | 19 | 1,603 |
| TCP, 1 worker | Tokio | 12,057 | 82,834 | 694 | 3,156 | 7 |
| | Unslow | 27,230 | 49,959 | 1,596 | 7,120 | 579,444 |

Both user and system time matter. The chain comparison here includes
a large system-time component. Its absolute CPU and switch counts
should not be transferred to other chain workloads. The scheduler
probe's `switches` field tracks changes in requester execution thread.
The process columns come from OS resource accounting. Neither field
measures individual task transfers. [Root measurements](../../evidence/compatibility/README.md)
include Unslow dequeue and move counters.

### Criterion and the two focused probes

At four workers, launching many local tasks reduced the paired median
Criterion time by 37.1%. Remote launches into workers kept busy by
yielding or spawning reduced it by 66.3% and 73.4% respectively. The
same external submission pattern with **idle workers** cost 657.9% more.
Individual changes ranged from +455.2% to +837.9%. This benchmark
submits 10,000 empty tasks from outside a runtime poll and only enters
`block_on` to collect results. Busy workers and idle workers exercise
different notification paths.

Each Criterion process reports seven estimates. These are 12 processes,
not 84 independent process windows. Criterion controls the number of
iterations, so its surrounding CPU and switch totals cannot be divided
by a fixed number of useful jobs.

In [two additional probes](results/focused.csv) at four workers, `four`
cut paired CPU by 76.8% and raised the median paired rate by 191.3%.
`dispatch` used 16.6% more CPU and delivered 1.7% fewer operations per
second. These probes remain outside the upstream decision.

## Fixed-rate HTTP

The same stock load-generator binary drove both servers through
16,358,400 checked responses across 576 launches. Matching the offered
rate does not tell us how much headroom the server retains. The
gate looks at server CPU per response, wall time including pacing,
p50 and p99. The raw records also include p99.9, client CPU and the
server's user time, system time and context switches.

At 10,000 requests/s and 16 connections with four workers, fork used
19.0% less CPU in the paired median. Server system time fell from
1,334 to 464 ms and voluntary switches from 85,668 to 47,182.
User time rose from 1,012 to 1,467 ms. The p99 rose by 44.7% with
both bounds above the limit. The same shift toward fewer switches
can therefore accompany higher latency.

At that request rate the four-worker relay saved 29.6% CPU but the
p99 interval ranged from −1.0% to +268.0%. At 15,000 requests/s on
12 workers, ping cost 96.8% more CPU. No HTTP configuration met every
upper bound. Seven remain open, and 17 have at least one loss.

The first HTTP invocation encountered an extra runtime summary in an
instrumented build. The original reader expected either a full set of
event records or no summary. The runner stopped before accepting a
result. We then validated the summary separately, retained it in the
JSON and started the series again with the same binaries. Every
planned pair from the corrected series is present.

## How the comparison was scored

- Ubuntu 24.04.4, eight AMD EPYC vCPUs, Linux x86-64, Rust 1.97.1.
  The original client requests 1, 2, 4 or 12 workers. Unslow uses
  one physical worker per owner. Both programs have the full feature
  set needed by the clients and use `--cfg tokio_unstable`.
- The acquisition order is reproducible. Every cell includes both
  launch orders equally often. The 1/2 and 4/12 lists were run as
  separate groups. Each kept the original case counts and six pairs.
  HTTP uses 12 pairs. The programs and raw checksums stayed fixed.
- The [replay](study.py) verifies plan, order, sample counts, settings
  and binary hashes, then calls the source revision's `gate.py` and
  `service.py`. A separate CLI replay checks the same 667 scheduler
  and Criterion rows and 96 service rows. The decision uses the
  upstream bounds and does not average away regressions.
- For six independent pairs the bounds span the observed minimum and
  maximum. For twelve pairs they use the third and tenth ordered
  changes. Most CPU and wall budgets are 5%. The primary latency
  limit is 10% with a 50 ns floor on scheduler probes. Idle costs have
  separate floors. Phase delay uses percentage points. Too few samples
  for a requested tail leave it open even with favorable values.
  Bounds apply per metric. They offer no simultaneous guarantee over
  hundreds of decisions.
- The [direction labels](tables.py) distinguish an upper bound inside
  the allowed regression from a gain of at least that magnitude. For
  example, chain at four workers has a p50 range from −11.7% to +22.9%.
  Use paired changes for decisions. A ratio of separate medians can
  even reverse the sign of a paired median.
- Keep every guest window. Steal ticks were positive in 519 of 1,536
  scheduler launches, all 12 Criterion processes, 320 of 576 service
  launches and 30 of 96 focused launches. Counts over the whole guest
  were respectively 5,970/2,200,699, 176/709,129, 4,620/1,035,060 and
  51/141,424 ticks. These are process envelopes on a shared guest.
  No claim of isolated cores or universal hardware behavior follows.

## Reproduce

[Scheduler probes](results/probes.jsonl.gz) · [Criterion](results/criterion.jsonl.gz)
· [HTTP](results/http.jsonl.gz) · [Focused cases](results/focused.jsonl.gz)

For an offline replay of the tables and process accounting, run from the
repository root with Python 3.11 or newer.

```sh
d=compat/tokio
python3 -B -m unittest discover -s "$d"
python3 -B "$d/tables.py" "$d/results/gate.csv" | diff -u "$d/TABLES.md" -
python3 -B "$d/accounting.py" "$d/results" | diff -u "$d/results/accounting.csv" -
```

For a complete statistical replay, [stage the verified source](README.md#how-to-replay)
with its original scheduler scripts. Choose an empty output directory.

```sh
python3 -B "$d/study.py" target/parity/source "$d/results" target/gate --focused
for f in gate.csv cells.csv focused.csv; do
  diff -u "$d/results/$f" "target/gate/$f"
done
```

To collect new data in an isolated Linux environment after staging and
linking, run these commands with new output paths. No tracing or application
edits are used. `compare.py` supports `--start-rep` for bounded chunks.
Keep every completed pair and concatenate contiguous repetitions for
each command in order.

```sh
out=target/fresh
mkdir "$out"
run_unslow_pair() { python3 -B compat/tokio/compare.py target/parity target/links "$@" --seed 8852; }
run_unslow_pair "$out/A" --workers 1 2 --reps 6
run_unslow_pair "$out/B" --workers 4 12 --reps 6
run_unslow_pair "$out/C" --suite http --reps 12
run_unslow_pair "$out/D" --suite criterion --reps 6
run_unslow_pair "$out/F" --cases dispatch four --reps 6
cat "$out/A" "$out/B" | gzip -cn > "$out/probes.jsonl.gz"
gzip -cn "$out/C" > "$out/http.jsonl.gz"
gzip -cn "$out/D" > "$out/criterion.jsonl.gz"
gzip -cn "$out/F" > "$out/focused.jsonl.gz"
gzip -cn target/links/links.jsonl > "$out/links.jsonl.gz"
python3 -B "$d/study.py" target/parity/source "$out" target/new-gate --focused
```
