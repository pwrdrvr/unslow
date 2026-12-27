# Waiting for a TCP connection

The [original runtime check](../profiles/README.md#full-runtime-check-and-the-socket-deadline)
sometimes failed to finish when three out of four workers were occupied.
Its ten-yield condition is an ordering expectation. A yield count cannot
establish that an accept has completed or that it will finish by a given time.

Here we asked for a narrower result. Establish one new loopback connection,
verify the endpoints, release the sockets normally, and repeat with no
other active requests. **Await the operation that signals readiness.** A
real elapsed-time deadline and a release path for occupied workers make
failures observable. None of these runs supersedes an upstream test result.

## Four-worker pool

[The one application body](accept.rs) runs with either dependency called
`tokio`. The process first accounts for any occupied workers. Then it
spawns the socket task, performs 64 warmups, and times 1,024 connections
with a fresh listener for each. The endpoint checks compare the accepted
socket's local address with the listener and both reported peer addresses
with the client. The process also checks that the socket job ended on a
pool worker distinct from the caller and any held workers. Each held poll
waits synchronously on a channel. Its release happens after the measurement,
including on a measurement deadline. A second process deadline caps a
stuck shutdown.

| Mode | What the connection task does |
|---|---|
| `yield` | Connect synchronously in one branch of `join!`, then yield until the accept branch sets a flag. Count every yield and keep waiting beyond ten. |
| `notify` | Use the same synchronous connect, then await a single `Notify` from the accept branch. |
| `accept` | After the synchronous connect, directly await the listener. |
| `connect` | Use `try_join!` with asynchronous connect and accept. |

The three synchronous connects are loopback controls. Blocking connect
inside an async poll can delay other tasks. For an application talking
to the network use the asynchronous form. A single task polls both
branches of `join!` and `try_join!` here.

The [384 processes](windows.jsonl.gz) completed all 393,216 measured
connections. The paired changes below are medians of 24 within-block
ratios. Positive values mean more cost for Unslow. CPU is process user
plus system time per connection. Elapsed includes setup, verification,
close and sample collection. p99 is the nearest-rank duration inside
each process. No timing row was excluded.

| Mode | Workers held | CPU change | Elapsed change | p99 change |
|---|---:|---:|---:|---:|
| Yield | 0 | −3.7% | −1.5% | −24.1% |
| Notify | 0 | +4.4% | +5.0% | −3.0% |
| Direct accept | 0 | +62.5% | +46.2% | +93.4% |
| Async connect | 0 | +82.5% | +57.1% | +142.5% |
| Yield | 3 | +55.3% | +32.2% | +45.5% |
| Notify | 3 | +66.6% | +42.9% | +99.9% |
| Direct accept | 3 | +53.8% | +39.1% | +92.9% |
| Async connect | 3 | +98.1% | +68.0% | +216.4% |

With three occupied workers, async connect cost a median 30.98 µs
of CPU on Tokio and 60.18 µs on Unslow. System time was 28.91 and
52.31 µs respectively. The median switch counts were about 0.01 and
4.08 per connection. All 24 Unslow processes used more CPU and elapsed
time and had a higher p99 than their matched Tokio processes. The
[full effects](effects.csv) also include user time, switches,
p50, p99.9, maximum and within-engine changes. With 1,024 observations
p99.9 is the second largest duration. Individual extremes have little
replication. Prefer absolute counts when the baseline approaches zero.

The yield loop reached at least ten yields this often out of 24,576
connections per cell.

| Held | Tokio | Unslow |
|---|---:|---:|
| 0 | 2,480 | 13,070 |
| 3 | 0 | 16,269 |

These observations count completed iterations in this particular loop.
They cannot be used as failure counts for the original runtime test.
In particular the accept branch can update its flag during the tenth yield.

## Changing where the listener runs

The [second experiment](layout.py) kept `one` and `measure` byte for
byte. It changed the runtime builder, the placement of any occupied
workers and the thread identity assertions. It compared both four-worker
pools with two caller-driven runtimes and an Unslow caller using
`separate_driver(true)`. The ordinary caller drives both the scheduler
and the reactor. The separate driver puts the reactor on its own thread.
All caller configurations require the socket task to finish on the caller.
With three holds, a distinct three-worker pool runs the unrelated waits.
The total CPU cost includes that pool. A held poll on the socket caller
itself could stop this whole application.

All [400 processes](layouts/windows.jsonl.gz) completed, each with
1,024 measured connections. Ten orders place each configuration in
each position twice. Both directions of each pairing occur five times.
Here are the process medians for fully asynchronous connect and accept.
All durations are microseconds per connection.

| Held | Where sockets run | CPU | Elapsed | p99 | Switches |
|---|---|---:|---:|---:|---:|
| 0 | Tokio pool | 29.52 | 30.21 | 50.67 | 0.006 |
| 0 | Unslow pool | 55.58 | 48.91 | 135.46 | 4.078 |
| 0 | Tokio caller | 27.74 | 28.27 | 46.28 | 0.006 |
| 0 | Unslow caller | 29.80 | 30.47 | 48.97 | 0.004 |
| 0 | Unslow caller, separate driver | 42.08 | 36.73 | 73.28 | 3.590 |
| 3 | Tokio pool | 30.71 | 31.28 | 51.59 | 0.006 |
| 3 | Unslow pool | 54.18 | 46.96 | 161.61 | 3.948 |
| 3 | Tokio caller | 28.19 | 28.91 | 51.77 | 0.004 |
| 3 | Unslow caller | 32.34 | 32.73 | 51.44 | 0.105 |
| 3 | Unslow caller, separate driver | 50.53 | 44.99 | 135.64 | 4.013 |

Across the [matched trials](layouts/effects.csv), switching the Unslow
pool to the ordinary caller lowered CPU, elapsed and p99 in all 20
async-connect pairs. With zero holds the paired median changes were
−49.7%, −38.8% and −61.3%. With three holds they were −42.4%,
−32.0% and −62.7%. Switching just the Unslow caller to a separate
driver raised CPU in all 20 pairs. The observations support avoiding
cross-thread readiness handoffs in this workload. They do not isolate
a particular kernel operation. Tokio's own caller used slightly less
CPU at both loads. There is no evidence here of a general win over Tokio.

For a serial, nonblocking listener a small setup change can keep the
socket task near the reactor. In an existing application leave the
body of `serve()` alone and run it on a caller that is free to drive
both sockets and spawned jobs.

```rust
let runtime = unslow::runtime::Builder::new_current_thread()
    .enable_all()
    .build()?;
runtime.block_on(serve())
```

Use an independent pool for long computations or offload blocking
operations. Keep the multi-thread runtime if the service depends on
parallel execution of those jobs. These are serial connections to new
listeners. They do not predict throughput on an established connection,
a concurrent HTTP server or a port shared by many clients.

## Why the socket budget matters

Two earlier pilots used 2,048 measured connections per process and
continued launching without waiting for outstanding TCP state to expire.
Both stopped on a ten-second deadline. The shared-address run stopped
after ten complete processes on Tokio notify with three holds. The run
with a different loopback address per process stopped after 102 on
Unslow async connect with no holds. That last completed window reported
65,536 sockets in `TIME_WAIT`, equal to this kernel's limit. Its
[build](pilots/fresh-partial.json) matches the ordinary bounded run.
The [pilot replay](pilots.py) verifies both completed prefixes and the
next scheduled command. There is no completion row for either timeout.
The timeout locations do not establish why they failed.

Two shorter [controls](pilots/report.txt) used the same endpoint checks.
In 64 progress checks, all processes (256 measured connections plus
64 warmups) finished before a 750 ms check, but the median check time grew from
12.2 ms for the first eight to 305.3 ms for the last eight. In a
separate 144-process run we timed the bind and connect operations in
notify mode with three holds. In the final eight blocks median bind time
on `127.0.0.1:0` reached 619 µs on Tokio and 560 µs on Unslow.
With different loopback addresses it was 3.77 and 3.74 µs. Fixed-port
controls took 4.04 and 4.51 µs. These are instrumented diagnostics. The
wide spread makes comparisons under uncontrolled port pressure unreliable.

The bounded runs kept ordinary socket close behavior and all kernel
settings. They use distinct loopback addresses per launch. Before a batch
the Linux TCP count in `/proc/net/sockstat` must be below 10% of
`tcp_max_tw_buckets` and the planned opens must fit below 90%. All
recorded endpoints must remain below 90%. Observed maxima were 52,236
and 47,370 respectively against a 65,536 limit. Counts sampled around
process launches cannot rule out transient peaks.

## Replay

The two Linux series used a shared eight-vCPU x86-64 guest, Rust 1.97.1,
[Unslow d35fe58](https://github.com/pwrdrvr/unslow/tree/d35fe5834522fb858aa7d984c48ba58bc67aaee2)
and Tokio 1.55.0. The binaries enabled `rt-multi-thread,macros,net,sync,time`.
CPU and switches come from [whole-process usage](../../../examples/shared/usage.rs).
Linux guest steal is measured across CPUs around the whole child process.
132/384 ordinary and 132/400 placement windows recorded steal, accounting
for 242 of 14,433 and 261 of 13,712 host ticks. The four-worker run
rotates all 24 orders of the four modes with both engine positions.
Do not pool measurements from the two builds.

Replay the published files with Python 3.11 or later.

```sh
set -eu
d=compat/tokio/accept
python3 -B -m unittest discover -s "$d"
python3 -B "$d/replay.py" | diff - "$d/effects.csv"
python3 -B "$d/layout_report.py" | diff - "$d/layouts/effects.csv"
python3 -B "$d/pilots.py" | diff - "$d/pilots/report.txt"
```

For a new run on disposable Linux, use a fresh output directory with
the historical runtime, cached registry packages and unused loopback
addresses. The examples below use Bash. Each batch refuses to start if
the headroom check fails. Allow TCP state to drain before **each** batch
and resume from the next unrecorded index. Do not discard a failed
window. The example sleeps allow ordinary expiry on the test system.

```bash
set -euo pipefail
d=compat/tokio/accept
out=target/accept-study
rt="$out/runtime"
mkdir -p "$rt"
git archive d35fe5834522fb858aa7d984c48ba58bc67aaee2 Cargo.toml Cargo.lock src tests examples | tar -x -C "$rt"
cargo fetch --manifest-path "$rt/Cargo.toml" --locked
python3 -B "$d/run.py" "$rt" "$out/pool"
python3 -B "$d/layout.py" "$rt" "$out/layouts" build
for block in 0 3 6 9 12 15 18 21; do
  python3 -B "$d/bounded.py" "$rt" "$out/pool" "$block"
  sleep 70
done
cat "$out/pool"/batch-{0,3,6,9,12,15,18,21}.jsonl > "$out/pool/windows.jsonl"
python3 -B "$d/replay.py" --runtime "$rt" --data "$out/pool" > "$out/pool/effects.csv"
for block in {0..9}; do
  python3 -B "$d/layout.py" "$rt" "$out/layouts" "$block"
  if [[ "$block" != 9 ]]; then sleep 70; fi
done
python3 -B "$d/layout_report.py" --runtime "$rt" --data "$out/layouts" > "$out/layouts/effects.csv"
```

For the two shorter controls use `python3 -B "$d/observe.py" "$rt" "$out/progress" 4 256 750`
and `python3 -B "$d/ports.py" "$rt" "$out/ports" 24 256` on separate
quiet loopback windows. The latter uses explicit ports. Neither is part
of the placement results.
