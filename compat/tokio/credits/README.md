# When one cooperative credit changes the latency distribution

**Keep the existing worker loop.** Grouping worker turns cut CPU on the
chain and yield workloads. The first grouping policy more than doubled
median latency on one-worker `frames`. A follow-up avoided most of that
increase but made `overflow` at eight workers slower in all eight pairs.
None of these patches are in the runtime.

This experiment isolates costs **within Unslow**. All six executables
run the same unmodified `scheduler_probe` from Tokio
[`50f229db`](../sources.sha256), with the application dependency
named `tokio` pointing to Unslow. The baseline runtime is `d35fe58`.
Stock Tokio 1.55.0 supplies its normal cooperative budget, channels,
timers and socket types. See the separate
[stock comparison](../PERFORMANCE.md) for an executor comparison.

## What changed

A pool worker enters a Tokio handle to give each user poll a fresh
cooperative budget. The worker's own cached waker normally takes it back
through Tokio after every turn. Two costs suggested independent changes.

| Build | Change relative to `base` |
| --- | --- |
| `move` | Transfer an owned waker's task reference straight into its matching home queue when the physical pool still owns the task there. Leave borrowed wakes and the ordinary fallback for foreign, migrated and caller-driven tasks in place. |
| `driver` | Wrap one turn in Tokio's cooperative future. A pending turn restores the allowance. Run up to 32 turns before returning to the outer loop. Reserving one credit leaves **127** of the usual 128. |
| `both` | Combine `move` and `driver`. |
| `restart` | Use `move` and enter `Handle::block_on` separately for every turn to give each poll the full 128. |
| `adapt` | Use `move` and group up to 32 turns. Start at 128, then reserve one credit on light turns. If a poll exhausts its budget, restore a full allowance for the next two turns. |

All variants retain the normal queue, park, shutdown and rescue machinery.
An empty queue still waits immediately. The [focused tests](wake_paths.rs)
check wake visibility when the sender blocks, foreign runtime entry,
duplicate wakes after shutdown and the number of cooperative operations
before a yield. The second round adds full recovery after a caught panic.
The precise credit values are observations for the pinned Tokio version.

## Results

Percentages are the **median of within-block percentage changes** from
`base`. A negative change in the table means lower cost or latency. Each
latency is a percentile of that process's samples. No pooled percentiles.

| Series | Case | Workers | Build | Pairs | CPU/op | Wall/op | p50 | p99 | p99.9 |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| delivery | frames | 1 | driver | 8 | +0.4% | +0.4% | +165.4% | −1.4% | −3.1% |
| delivery | frames | 1 | both | 8 | −3.0% | −3.0% | +160.7% | −4.7% | −4.8% |
| tension | yield | 4 | both | 24 | −12.1% | −11.4% | −12.1% | −10.5% | −7.0% |
| tension | yield | 8 | both | 24 | −11.7% | −11.5% | −11.9% | −9.1% | −12.7% |
| tension | mutex | 8 | both | 24 | −7.3% | −6.6% | −5.4% | −6.2% | −6.7% |
| main | chain | 4 | restart | 8 | +15.9% | +15.8% | +15.2% | +18.0% | +14.4% |
| main | chain | 4 | adapt | 8 | −8.5% | −8.5% | −9.2% | −5.8% | +1.1% |
| main | frames | 1 | adapt | 8 | +3.1% | +3.1% | +2.4% | +2.2% | +4.7% |
| main | frames | 4 | adapt | 8 | +1.3% | +6.9% | +2.6% | +15.3% | +16.3% |
| main | yield | 8 | adapt | 8 | −9.5% | −9.6% | −10.6% | +0.5% | +21.2% |
| busy | overflow | 8 | adapt | 8 | +13.4% | +22.2% | +29.2% | +13.9% | +16.4% |

The one-worker `frames` case makes the risk visible. Twelve tasks process
3,000 batches each, 64 messages per batch. Each records the batch latency
and resets a timer during the work. The same 2,304,000 messages and 36,000
samples produced exactly 18,000 Unslow polls in every `base` and `move`
launch, and 19,128 in every `driver` and `both` launch. The median of
process p50 values rose from 6.56 to 17.20 µs for `driver`. All eight
pairs were slower at p50. The changed poll count is consistent with
different cooperative stopping points. The patch also changes outer
worker turns, so these runs cannot assign the effect to one instruction.
All four follow-up executables reported 18,000 polls here.

A [receive-count model](frames.py) also explains why a 6.27% change in
polls can affect the middle of the distribution. Each task yields
**after** timing every 32nd batch. That gives 93 stretches of 2,048
receives and a final stretch of 1,536. The next receive after an exhausted
allowance must wait for a fresh poll. With 128 credits, the predicted
stops are before the first receive of batches 3, 5, …, 31. With 127,
they fall within batches 2, 4, …, 32, after 63 down to 48 receives.

The model predicts 16,872 versus 18,000 interrupted batch timers, with
34,872 of 36,000 positions changing status. With 127 credits, if those
batches all take longer, the original nearest-rank p50 is the last
uninterrupted sample. The model only predicts stopping points.
It matches the total polls in **192 of 192** frame launches across all
worker counts, plus **768 of 768** refresh and renew launches without the
channel. Those controls needed 1,128 polls each for the 12 initial polls
and 93 explicit yields per task. No individual stop timestamps were recorded.

Across one, four and eight workers, `adapt` used less CPU in every one
of 24 paired chain runs. `restart` used more in all 24. The change to
wake ownership alone was smaller. In 106 case/width/series cells,
`move` had lower median paired CPU in 66, with 12 improving both CPU
and elapsed by more than 5%. These cells repeat some workloads. We kept
the simpler publication path given the inconsistent benefit.

## Machine code and measurement limits

In the [linked disassembly summaries](asm), each binary has 19 selected
`waker::wake` bodies. `base` and `driver` have 76 explicit x86 `lock` sites
and zero memory `xchg` sites across those bodies. With `move` there are
133 and 38. The matching bodies now contain both the specialized queue
path and a fallback. The 19 `wake_by_ref` bodies in every binary have
38 and zero. These are **static instruction sites**. They cannot give
the number of executed atomic operations or identify inline reference
counts by opcode.

Rust 1.97.1, Linux x86-64, eight shared virtual CPUs, no affinity pin.
We used the original full rounds for [19 cases](work.json), fresh
processes, one scheduler thread per requested worker, and balanced
four-order blocks. The first series used `base/move/driver/both`.
The second used the **same base and move binaries** alongside
`restart/adapt`. The original `socket` screen has only four blocks at
one and four workers. `tension` repeats six cases at four and eight
workers for 24 blocks. The other groups use eight blocks at one, four
and eight workers. Groups were collected separately.

All 4,096 launches are included, with 4,200,128,000 operations across
unlike cases. Operation definitions differ. We do not aggregate rates.
The guest recorded 4,570 steal ticks in 935,387 whole-machine ticks
around the processes. Small differences on this host warrant caution.
`cpu` and `wall` in the report use the probe timer and CPU counters,
divided by operations. `process_user` and `process_sys` cover the entire
subprocess, also per operation. Switches, polls and parks are totals.
[summary.csv](summary.csv) includes all 569 comparisons, counts of
lower results and a sensitivity check requiring both windows to have
at most 1% steal. Empty ratio fields have no valid denominator or
secondary sample. The detailed report also gives absolute medians,
individual extrema and ranges after dropping any one block.

## Replay

From the repository root, Python 3.10 or later suffices for saved runs.

```sh
study=compat/tokio/credits
python3 -B -m unittest discover -s "$study"
python3 -B "$study/summary.py" --check
python3 -B "$study/frames.py"
python3 -B "$study/effects.py" delivery
```

The checks validate [archive hashes](raw.sha256), binary identities,
process order, worker records, counters, percentiles and fixed counts.
The upstream probe validates the work during execution. The stored
rows do not include an application result digest.

For fresh Linux runs, provide a local Git repository containing
`50f229db` as `TOKIO_REPO` and a new output directory. The build exports
the pinned runtime, applies the patches in the exports, checks the
[runtime hashes](runtime.sha256), runs the tests and links the same
application against each variant. It uses GNU `patch`, `sha256sum`,
`objdump` and the [source staging tool](../stage.py).

```sh
work="$PWD/target/credit-run"
mkdir -p target
bash "$study/build.sh" "$work" "$TOKIO_REPO"
mkdir "$work/raw"
for group in actors others delivery tension socket main busy
do
    python3 -B "$study/sample.py" "$work" "$group" | gzip > "$work/raw/$group.jsonl.gz"
done
python3 -B "$study/summary.py" --raw "$work/raw" > "$work/summary.csv"
```
