# Repeating the unchanged Tokio scheduler workloads

**Three settings cleared every improvement threshold on both Unslow
revisions.** They were cancellation at four workers, tree at two and
watchdog at two. Twenty-seven of 128 settings saved at least 5% on both
CPU and elapsed time in every pair on both revisions. Twenty-five had
at least one confirmed regression in each run. These groups overlap.
A better average cost can come with a slower median request.

[All 159 settings](TABLES.md) · [Every interval](results/gate.csv) ·
[Comparison with the first run](results/comparison.csv) ·
[Worker participation](results/width.csv) · [Host load](results/exposure.csv)

The [first study](../PERFORMANCE.md) used `d5813d4`. This repeat uses
[af56442](https://github.com/pwrdrvr/unslow/tree/af564420bda4599733a58326b24287c29e12b94d).
It includes the changes to external admission, peer recovery, yield
ordering and stalled queues. Both studies compare each runtime against
stock Tokio 1.55.0. All 30 linked stock binaries have identical SHA-256
digests between studies. All 30 Unslow binaries changed. We acquired the
studies separately on a shared Linux guest. Use the paired controls in
each study. A change between these reports cannot isolate a particular
runtime patch.

## Which results held up?

| Repeat | All gains | Inside both limits | Other within limits | Open | At least one loss |
| --- | ---: | ---: | ---: | ---: | ---: |
| 32 scheduler probes × 4 widths | 5 | 4 | 10 | 71 | 38 |
| Seven Criterion estimates, 4 workers | 4 | 0 | 1 | 2 | 0 |
| Eight HTTP settings × 3 widths | 0 | 2 | 0 | 11 | 11 |

The upstream gate fails again. Among 763 metrics, 355 met the upper
bound, including 156 that established an improvement. Another 87
regressed and 321 were inconclusive. Among the 30 scheduler settings
with CPU and elapsed gains on this repeat, 12 met every upper bound,
11 had unresolved results and seven failed another metric.

Across both studies, 13 scheduler settings met every upper bound and
21 had a regression on the same metric. The remote idle Criterion
estimate changed direction, from +658% on the original run to −34%
here. Both busy remote estimates improved in both runs. The two HTTP
settings within all limits in this repeat were pipeline at 600 requests/s
on one and twelve workers. Neither met all bounds previously. Ten HTTP
settings showed a loss on the same metric in both studies.

## Matched costs and latency

The table shows the median paired change in each cost on the repeat.
Negative favors Unslow. The scoring code applies its own noise floors.
The [full report](TABLES.md) includes secondary latencies and fairness.

| Probe | Workers | CPU | Elapsed | p50 | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Chain | 1 | +39.3% | +39.6% | +43.5% | +22.1% | +17.2% |
| Chain | 4 | −51.5% | −30.6% | +28.8% | −75.5% | −35.2% |
| Chain | 12 | −52.0% | −32.3% | +27.1% | −77.2% | −37.3% |
| Tree | 2 | −68.3% | −46.0% | −31.2% | −62.0% | −57.4% |
| Cancel | 4 | −84.9% | −64.0% | −65.6% | −69.1% | −61.9% |
| TCP | 1 | +160.8% | +81.0% | +79.6% | +101.7% | +119.2% |
| Lanes | 12 | +31.3% | +16.2% | +26.0% | −7.2% | −3.7% |

On **chain at four**, every launch handled 600,000 operations. The
paired p50 range was +20.0% to +48.6%, despite consistently better p99.
Every pair finished sooner, but the smallest elapsed saving was only
2.8%. One Unslow worker handled every recorded poll in each launch.
All four stock workers participated. The [process counters](results/accounting.csv)
show median user time of 773 versus 602 ms, system time of 503 versus
9 ms and voluntary switches of 181,926 versus 1,969 for stock and Unslow.
These whole-process counters include setup and teardown. The timed
region averaged about 1.45 versus 1.02 cores by the median of CPU divided
by elapsed time. The cost reduction here comes with less concurrent work.

The independent **CPU** probe at the same width used all four workers
in every launch of both arms. Both used about 3.8 cores. Unslow's paired
CPU and elapsed changes were both +1.1%, with unresolved bounds.
Worker participation counts distinct recorded pollers in a process.
It cannot show that those workers all ran at once.

The two [focused programs](results/focused.csv) have no upstream limits.
At four workers, `four` used 74.6% less CPU per result, with 152% higher
rate and 79.2% lower p99. At that width `dispatch` used 16.9% more CPU.
All six CPU comparisons for each pointed the same way. The dispatch
p99 range of −17% to +829% leaves the tail uncertain.

## Host interference and counting rules

Both acquisitions used x86-64 Linux guests with eight virtual CPUs,
Rust 1.97.1, one physical worker per Unslow owner and full clients built
with `--cfg tokio_unstable`. Twelve workers oversubscribe the guest.
Stock Tokio still supplies driver and library primitives as described in
[where the work runs](../README.md#where-the-work-runs). We used the
unchanged sources at `50f229db936b630c423c5fb2b7facf7d5772fe31`, the
same seed 8852 and the [original decision rules](../PERFORMANCE.md#how-the-comparison-was-scored).
Six ordered pairs give bounds at the observed extremes. Twelve HTTP
pairs give the third and tenth ordered changes. Decisions are per metric.

No launch was trimmed. These are whole-guest `/proc/stat` deltas
covering each process, including time outside the measured application
interval. Zero recorded ticks cannot exclude contention.

| Repeat | Processes | Positive steal ticks | Steal / all guest ticks |
| --- | ---: | ---: | ---: |
| Scheduler | 1,536 | 894 | 11,916 / 2,008,713 |
| Criterion | 12 | 12 | 12,504 / 686,406 |
| HTTP | 576 | 560 | 36,680 / 1,037,062 |
| Focused | 96 | 69 | 553 / 123,177 |

The [sensitivity check](exposure.py) keeps a pair only when **both**
processes meet the specified host condition. At most 1% recorded steal
retains 578/768 scheduler pairs and 91/288 HTTP pairs. Zero recorded
steal retains 210 and two respectively, leaving 46 scheduler settings
without a pair. For chain at four, five pairs survive the 1% filter.
Their paired medians are CPU −52.0%, elapsed −31.6%, p50 +25.7% and
p99 −76.1%. No pair survives the zero-tick filter for that setting.

These subsets can unbalance order and favor shorter launches. They give
descriptive raw ratios only. For example, the raw change in lanes p50 at
twelve workers is +44.1% while the floor-adjusted gate gives +26.0%.
The gate always uses the full sample. The shared guest limits how far
to generalize these numbers, especially for HTTP.

## Reproduce

[Linked binaries and sources](results/links.jsonl.gz) ·
[Scheduler processes](results/probes.jsonl.gz) · [Criterion estimates](results/criterion.jsonl.gz)
· [Service windows](results/http.jsonl.gz) · [Focused processes](results/focused.jsonl.gz)

Run from this repository with Python 3.11 or newer. The offline tests
check the separate tables, binary identities and counter summaries.

```sh
d=compat/tokio/dec27
python3 -B -m unittest discover -s "$d"
python3 -B "$d/repeat.py"
python3 -B "$d/exposure.py" | diff -u "$d/results/exposure.csv" -
python3 -B "$d/width.py" | diff -u "$d/results/width.csv" -
```

To replay all 763 decisions per study, use a trusted checkout containing
the frozen Tokio objects at `$TOKIO_REPO`. Staging verifies all 401 input
files. These commands use fresh output directories.

```sh
set -eu
d=compat/tokio
mkdir -p target/after
git archive af564420bda4599733a58326b24287c29e12b94d Cargo.toml Cargo.lock src examples tests README.md | tar -xf - -C target/after
python3 -B "$d/stage.py" --runtime target/after --git "$TOKIO_REPO" target/parity
python3 -B "$d/dec27/repeat.py" --source target/parity/source
```

For new measurements in an isolated Linux environment, first link with
`python3 -B "$d/link.py" target/parity target/links --groups scheduler`.
Check [engine identity](../README.md#how-to-replay) before collecting
the [same five launch groups](../PERFORMANCE.md#reproduce). The saved
acquisition used `--start-rep` to split the scheduler into one repetition
per invocation, HTTP into three, Criterion into two and the focused
programs into six. All repeats appear in original order within each
group. The source-aware replay checks the order, program hashes, work
counts, service client identity and metric decisions.
