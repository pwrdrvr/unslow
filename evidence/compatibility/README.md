# CPU, progress and tails after the Tokio API expansion

Unslow at [d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878)
cost less CPU per job and finished sooner than crates.io Tokio 1.55.0 in
13 of 21 workloads for each pool size. Applying the existing tail checks
reduces that to seven wins for U1 and nine for U4. All six socket echo
comparisons and all six skew comparisons failed at least one check.

| Comparison with Tokio | Win | Other | Loss |
| --- | ---: | ---: | ---: |
| U1 with one worker per owner | 7 | 3 | 11 |
| U4 with four workers per owner | 9 | 4 | 8 |

[All 63 settings](TABLE.md) · [378 measurements](timing.csv) ·
[Rescue](rescue.csv) · [Calibration](calibrate.csv) ·
[Linked x86-64 instructions](linked.csv) · [Linux syscall replay](calls.csv)

On eight owners, a chain job cost 3,946 ns of process CPU on Tokio,
755 ns on U1 and 749 ns on U4. Rates were 2.02, 8.30 and 8.31 million
jobs per second. On one owner, the same costs were 527, 534 and 540 ns.
Provisioning more workers alone does not explain the improvement.

The largest socket problem appeared at one owner. U1 cost 23.36 µs of
CPU per job against 11.73 µs for Tokio. Of this, 19.37 and 8.80 µs were
system CPU. Median switches for 16,384 jobs rose from 22 to 32,047.5 and
p99 from 449 to 1,385 µs. Unslow's pool uses a separate Tokio I/O thread.
The [optional batching experiment](../../experiments/echo/README.md)
includes its own timer and latency tradeoffs. This comparison leaves it off.
At eight owners U1 improved both CPU and rate for echo but p99.9 grew
from 362 to 887 µs.

## What was measured

The Linux guest ran Ubuntu 24.04.4 on eight AMD EPYC vCPUs with Rust
1.97.1. There was no affinity restriction. One, four and eight describe
the intended concurrency, not CPU quotas. U4 can run an old poll and a
replacement at once. The submitting thread, coordinator, I/O driver
and reserves are all in the process measurements. Guest-wide accounting
reported 15 steal ticks out of 44,620 ticks across the child windows,
with nonzero steal in seven windows. No rows were excluded. Steal ticks
are coarse and span whole processes. They cannot rule out preemption.

As a [sensitivity check](sensitivity.csv), keeping only the 119 complete
triples with zero reported steal preserves the 13 favorable CPU and
throughput comparisons for U1. The U4 count drops from 13 to 11. Also
requiring a lower p99 leaves nine and ten, respectively, with or without
the seven affected triples. Every individual chain pair at eight owners
favored both Unslow settings on those three measures. This direction-only
check is separate from the minimum-effect and tail limits above.

The [same async code](../../examples/shared/work.rs) is compiled with both
imports. The six trials cover all six permutations of the three engines
for every profile and budget. Each engine runs twice at each position. Each fresh
process runs a warmup then a fixed number of useful jobs. The measurement
includes task construction, coordination, ordered collection and, for
echo, socket setup. It excludes runtime construction, warmup, sorting,
the per-index result check, final output disposal and pool destruction.
Cleanup can overlap a measurement boundary. All jobs and profile checksums
matched. Fanout, skew and inject include time waiting on earlier handles.
They cannot identify the end of an individual child's computation.

CPU is process user plus system time divided by completed jobs. Tails
are medians of per-process percentiles. A loss takes precedence if CPU
rises over 5%, throughput falls over 5%, p99 rises over 5% or p99.9
rises over 10%. A win needs at least 5% less CPU and 5% more throughput.
Other results include small differences and tradeoffs. This screen
does not establish statistical significance.

`moves` records actual dequeues on a different worker from the one
designated at placement. `batches` and `handoffs` count transfers and
driver changes. A client-observed change in thread is a separate event.
The Tokio transfer columns are empty. A zero would imply an observation.

## Blocked parent

One parent spawns a child, then tries a synchronous receive with a
20 ms timeout. Across 100 attempts per setting, the child signalled
in time in every U4 case and every U1 case with at least two workers.
All Tokio controls and U1 with one worker waited out all 100 attempts.
At budget one the U4 p99 from spawn to first child poll was 1.27 ms.
The child can run before the parent starts waiting. These results
measure one adversarial dependency with two warmups and the same pool
between attempts. They give no progress guarantee if every worker blocks.

The separate calibration saw 200,000 calls to the OS yield primitive
and just two switches in that window. It also exercised async yields
and half a second of idle time with each pool. System time, system calls
and switches measure different things. The linked binary inspection
counts instruction sites in 26 matched symbols, including slow and unwind
paths. Its 96 explicit lock prefixes and 28 memory exchanges cannot
tell us how many times they execute or which are Arc operations.

## Where system calls matter

I replayed the same binary once per setting for three workloads at one
and eight owners. The [18 separate traces](calls.csv) include setup,
warmup, validation and shutdown. The runner checks each result against
the untraced workload, pool size and checksum. Tracing can change the
order of wakeups. The time and switch counts below come exclusively
from medians over the six untraced processes for each setting.

* At eight owners, the chain used 3,900 ns of user CPU per job on Tokio
  and 711 on U1. System CPU was only 32 and 17 ns respectively. Neither
  the 595 versus 154 traced futex calls nor the kernel time accounts for
  the large user CPU gap.
* Injection at eight owners illustrates why calls alone can mislead.
  U1 had 31,886 traced futex calls against Tokio's 16,328. In ordinary
  runs U1 used less system CPU per job (184 versus 296 ns) and fewer
  switches (4,503.5 versus 6,018.5 for 131,072 jobs).
* The one-owner echo traces show 37,114 `epoll_wait` calls for U1 and
  1,238 for Tokio. U1 also had *fewer* traced futex calls (35 versus
  93) despite its much higher untraced switch count. The follow-up
  [caller-driven experiment](../../experiments/caller/README.md)
  varies where the reactor runs and records zero-time polls separately.

## Replay

The commands below use the current reporting scripts with the measured
runtime. The benchmark was built with `--features tokio`. Only echo
enables a driver. The separate [upstream compatibility study](../../compat/tokio/README.md)
uses `full` and its own fixed workloads. Do not pool the two series.

```sh
cargo build --locked --release --features tokio --examples
bin=target/release/examples
"$bin/rescue" 100 > rescue.csv
"$bin/calibrate" > calibrate.csv
python3 -B scripts/bench.py --binary "$bin/compare" --repeat 6 --cpus 1 4 8 --out timing.csv
awk -F, 'NR==1 || ($1~/^(chain|inject|echo)$/ && ($6==1 || $6==8) && $2==1)' timing.csv > subset.csv
python3 -B scripts/inspect_linux.py trace subset.csv --binary "$bin/compare" > calls.csv
objdump -d --demangle --no-show-raw-insn "$bin/compare" \
  | python3 -B scripts/inspect_native.py > linked.csv
python3 -B scripts/results.py --placement all --input evidence/compatibility/timing.csv > replay.md
diff -u evidence/compatibility/TABLE.md replay.md
python3 -B evidence/compatibility/sensitivity.py | diff -u evidence/compatibility/sensitivity.csv -
```

The measured compare binary had SHA-256
`f716f656295076ba9df70f7ebca9c4641298334f49f3d1b08c7571817e139b77`.
To use `results.py` on new data, pass `--input timing.csv`. Add `--csv`
for extrema and more counters.
