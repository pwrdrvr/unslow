# Yielding after a reply

A sender can make a receiver runnable and then spend 200 µs in a calculation.
A receiver on the same worker has to wait for a poll boundary. The experiment
keeps the calculation and adds one `tokio::task::yield_now().await` after
sending and before each such calculation. It checks the original code and
the edit separately on Tokio 1.55.0 and two revisions of Unslow.

## The queue decision

Unslow keeps a hot entry for a newly runnable sibling or parent. After three
consecutive handoffs a waiting FIFO entry goes next. On `bf21eb7` the FIFO
could be empty until the sender yielded. The sender then became its first
entry and took the turn ahead of the receiver it had just woken.

At that limit, if the FIFO is empty, put the waiting hot entry in the FIFO
just before the requeued task. An older FIFO entry still keeps its turn.
The worker still checks for incoming submissions at the handoff limit.
There is no new clock read, lock, atomic operation, helper or thread wake
in this decision. It applies to any wake during a poll that returns
`Pending`. It does not interrupt a running calculation.

[Order tests](../../tests/yield_progress.rs) exercise pool and caller workers,
the caller with a Tokio reactor, a blocking replacement and an existing
FIFO. One control wakes a suspended receiver with an older sibling waiting.
The sibling runs first. Aborting it before the yield still consumes its
turn, drops its future and invokes no user poll. Another control checks
both peers on each of 512 alternating turns with duplicate in-poll wakes.
Five of eight tests failed on the previous runtime. Both older-sibling
controls and the existing FIFO case already passed. All eight passed in
100 consecutive release runs after the change. All seven runtime identity
checks passed. The [197-program rerun](results/replies/tests.jsonl.gz)
reproduced every individual outcome in the original compatibility report.

## Application controls

The [builder](replies.py) checks all 401 source hashes for `50f229db`.
It makes a second client by redirecting one module and inserting the yield
immediately before the two `burn(200)` calls. The unchanged programs use
the same dependency lock. Each run collects 10,000 timings.

* **Single** submits to a worker, descends through three nested spawns,
  spends 30 µs in the original loop and notifies a waiting receiver.
  It waits for both the receipt and the end of the 200 µs section.
* **Double** adds an empty spawn between notification and calculation.
  On Unslow it can push the receiver from the hot slot to the FIFO.
* **Phase** exchanges 1,270,000 messages over two bounded channels. Only
  every 127th reply carries a timestamp and precedes a 200 µs section.
  The relay is joined before exit. Costs per measured reply include the
  intervening 126 exchanges.

A late reply here means a delay of **at least 100 µs** measured inside the
receiving task from the timestamp supplied by the sender. A low reply
delay says nothing about when the calculation finished. Both loops burn
a specified duration of wall time. Preemption can reduce executed
instructions, so equal message counts do not establish equal instruction
counts. An application must be able to suspend at this point. Releasing
a guard or completing an indivisible transaction can be a prerequisite.
A yield offers an opportunity for other work and gives no timing guarantee.

### Discovery

In [192 launches](results/replies/pilot.jsonl.gz), eight blocks rotated
four programs through every position and ordered adjacency twice. On one
worker the median fraction late with a yield was 2.025% on Tokio and
100% on the original Unslow for single. Adding the empty spawn gave
2.425% and 0%. On phase the corresponding fractions were 0% and 100%.
Without a yield all six fractions were 100%. On four workers the edit
alone took single from 26.705% to 26.505% on Unslow, double from 27.57%
to 4.36% and phase stayed at 100%. The [paired deltas](results/replies/pilot.csv)
are medians of differences. The scheduler change came after this screen.

### Six programs on the same host

In [216 new launches](results/replies/change.jsonl.gz) the same Linux
x86-64 guest ran all six programs in each block. Each appeared once per
position and followed each other program once across six blocks per cell.
The two stock executables and both before executables match the discovery
series by SHA-256. All programs used Rust 1.97.1, Tokio 1.55.0, the same
lockfile and no interval override. No CPU affinity was set. Unslow
had one physical worker per owner, with no spare workers.

Median percentage of the 10,000 sampled replies taking at least 100 µs

| Case | Workers | Tokio | Tokio + yield | Before | Before + yield | After | After + yield |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Single | 1 | 100 | 2.030 | 100 | 100 | 100 | 0 |
| Double | 1 | 100 | 2.425 | 100 | 0 | 100 | 0 |
| Phase | 1 | 100 | 0 | 100 | 100 | 100 | 0 |
| Single | 4 | 6.365 | 0.530 | 27.980 | 29.245 | 28.765 | 2.820 |
| Double | 4 | 5.855 | 0.145 | 28.495 | 2.390 | 25.625 | 2.255 |
| Phase | 4 | 46.960 | 0 | 100 | 100 | 100 | 0 |

With one worker, **zero of 180,000** sampled replies in the yielded
application missed the cutoff on the new scheduler. All 180,000 missed it
without the yield. A scheduler cannot infer a safe place to interrupt
a synchronous loop. With four workers, single and double still lost to
Tokio on the late fraction after the edit. Single ranged from 70 to
2,759 late replies per 10,000. Phase had zero late replies in all six
yielded processes on each engine at four workers after the change.

The following isolates the runtime change with the same yield in both
versions. Times are medians of process percentiles. Percent changes are
medians of six within-block ratios against `bf21eb7`. Negative means
lower. CPU and wall include the calculation and the joins in the timed
window. The [full contrasts](results/replies/change.csv) also give p50,
ranges, whole-process user and system time, context switches and worker
poll counts. Neither these process tails nor the CPU deltas are pooled.

| Case | Workers | Before p99 µs | After p99 µs | CPU | Wall | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Single | 1 | 204.841 | 0.760 | −0.08% | −2.97% | −99.08% |
| Double | 1 | 1.195 | 0.940 | −1.24% | −1.82% | −34.37% |
| Phase | 1 | 202.856 | 0.325 | +0.06% | +0.06% | −99.74% |
| Single | 4 | 231.991 | 223.641 | +1.03% | +0.86% | **+38.48%** |
| Double | 4 | 222.016 | 224.081 | −0.46% | 0.00% | **+14.28%** |
| Phase | 4 | 204.926 | 0.470 | −0.48% | −0.27% | −99.35% |

The near-flat CPU medians reflect the long synchronous work. Against
Tokio with the same yield, one-worker phase still used 5.35% more CPU
with p99 51% higher. Four-worker phase used 13.66% less CPU with p99
37.19% lower. These results are specific to the message pattern and VM.
The guest reported 2,938 steal ticks in 390,948 total ticks in discovery
and 6,734 in 449,689 in confirmation. At least one was recorded in 176
of 192 and 201 of 216 process windows respectively. These are guest-wide
counters. All launches are included.

## Other workloads

The change in [`28f3003`](https://github.com/pwrdrvr/unslow/commit/28f300332c4453e83c3d7c463aeb107b4860bf14)
is for progress after a voluntary yield. There is no broad CPU improvement
in the [original seven workloads](../../examples/shared/work.rs).
Each of 42 settings pairs builds with alternating order and checks job
counts, results, budgets, CPU arithmetic and queue counters.

* [Open placement](results/replies/open.csv) had six pairs per setting.
  At four owners the yield workload used 11.0% more CPU on U1 and 23.3%
  more on U4. Rates fell 21.1% and 15.7%. Across all settings there were
  1,032 guest steal ticks in 44,498 ticks.
* [Fixed placement](results/replies/pinned.csv) used the first one, four
  or eight guest CPUs according to budget. The guest exposed eight
  distinct core IDs. Two complete repeats gave 12 pairs per setting.
  Four-owner yield CPU changed by −1.7% on U1 and −4.3% on U4. Rates
  changed by −5.8% and +3.9%. The earlier CPU losses did not consistently
  repeat. Eight-owner U1 chain CPU **rose 7.0%**, with five of twelve
  pairs lower. Of 42 median CPU changes, 40 were within ±5%. There were
  370 guest steal ticks in 80,756 ticks.

All [open](results/replies/open.csv.gz) and [pinned first](results/replies/pinned-1.csv.gz)
and [second](results/replies/pinned-2.csv.gz) records are retained. An empty
percentage field means at least one baseline value was zero. The linked
x86-64 builds [before](results/replies/native-before.csv) and
[after](results/replies/native-after.csv) show a separate `Queue::requeue`
body in the latter. The caller's `finish_turn` went from 87 to 18 counted
instructions. Counting sites in a function that now calls another function
cannot establish instructions executed per turn.

## Replay

From the repository root, using Python 3.10 or later on the recorded data

```sh
set -e
u=compat/tokio
r=$u/results/replies
python3 -B -m unittest discover -s "$u" -p test_replies.py
python3 -B "$u/turns.py" check-tests --data "$r/tests.jsonl.gz"
python3 -B "$u/replies.py" report "$r/pilot.jsonl.gz" "$r/before.json" | cmp - "$r/pilot.csv"
python3 -B "$u/reply_change.py" "$r/change.jsonl.gz" "$r/before.json" "$r/after.json" | cmp - "$r/change.csv"
python3 -B "$u/reply_controls.py" "$r/open.csv.gz" | cmp - "$r/open.csv"
python3 -B "$u/reply_controls.py" "$r/pinned-1.csv.gz" "$r/pinned-2.csv.gz" | cmp - "$r/pinned.csv"
```

For fresh Linux trials, set `TOKIO_REPO` to a trusted checkout containing
the pinned Git objects. Use an empty output directory on a reserved host.
The scripts reject changed Rust inputs, missing launches, different order,
binary substitutions and percentiles inconsistent with the late counts.
The changed program is generated locally. The manifests include source
and binary digests. Rebuilt binaries can have different hashes on another
machine. The replay checks each against its own manifest.

```sh
set -eu
u=compat/tokio
d=target/reply-study
mkdir -p "$d"
mkdir "$d/old" "$d/new"
git archive bf21eb79e9729d6decc4035cd8683afb93454c68 Cargo.toml Cargo.lock src examples tests | tar xf - -C "$d/old"
git archive 28f300332c4453e83c3d7c463aeb107b4860bf14 Cargo.toml Cargo.lock src examples tests | tar xf - -C "$d/new"
python3 -B "$u/stage.py" --git "$TOKIO_REPO" "$d/input" --runtime "$d/new"
for b in old new; do
    python3 -B "$u/replies.py" build "$d/input/source" "$d/bin-$b" "$d/$b" "$d/cache-$b"
done
python3 -B "$u/replies.py" run "$d/pilot.jsonl" "$d/bin-old"
python3 -B "$u/replies.py" report "$d/pilot.jsonl" "$d/bin-old/replies.json" >"$d/pilot.csv"
for h in 0 1; do
    python3 -B "$u/reply_change.py" "$d/half-$h.jsonl" "$d/bin-old" "$d/bin-new" --collect "$h"
done
cat "$d/half-0.jsonl" "$d/half-1.jsonl" >"$d/change.jsonl"
python3 -B "$u/reply_change.py" "$d/change.jsonl" "$d/bin-old/replies.json" "$d/bin-new/replies.json" >"$d/change.csv"
```

For the root controls, compile `compare` inside each exported runtime with
`cargo build --locked --release --features tokio --example compare`.
Pass the two release executables to [pair.py](../../scripts/pair.py) in
old, new order with `--cpus 1 4 8 --repeat 6 --profiles chain compute fanout yield inject echo skew`.
For fixed placement use a wrapper for each executable which calls
`exec taskset -c 0-$(($3 - 1)) /path/to/compare "$@"`. Here `$3` is the
budget. Run twice and give both CSVs to `reply_controls.py`.
