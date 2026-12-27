# One-owner services with a synchronous root

When a TCP or Unix socket service needs just one worker, try driving
the reactor and the spawned tasks on that worker. Across eight paired
launches each, Unslow used **56% less CPU on TCP and 66% less on Unix
sockets** than its usual one-worker pool. The paired p99 fell 42% and
56%. Both improved in every pair. Tokio with the same setup still used
less CPU in seven of eight TCP pairs and six of eight Unix socket pairs.

A service that can keep the caller inside the event loop can use
[the simpler caller setup](../../experiments/caller/README.md). This
experiment tackles a different case. The controller can block on a
synchronous operation such as reading stdin while work on the server
needs to continue.

## What changes in the application?

[The adapter](one_driver.rs) creates one thread to drive a current-thread
runtime until shutdown. The original caller uses its handle to poll
the root, which can borrow local data and need not implement `Send`.
Ordinary application spawns stay on the selected executor. On Unslow
the current-thread adapter lets Tokio drive I/O and timers alongside
Unslow's queue. A spawned task that blocks the worker also stops that
reactor. Use this setup only when the spawned jobs cooperate.

```rust
// Use the selected dependency under the name tokio. Put one_driver.rs
// beside this module.
mod one_driver;

let rt = tokio::runtime::Builder::new_current_thread()
    .enable_all()
    .build()?;
let rt = one_driver::Driver::start(rt);
rt.block_on(serve());
```

The [generator](driver.py) replaces the builder constructor and wraps
the resulting runtime, leaving the control loop, handlers, request rate,
socket code, arithmetic and checks intact. The original worker argument
is one. Current-thread runtimes have one logical worker. The adapter
checks that and the runtime flavor. Tests cover a synchronous root
waiting for TCP and timer work, nested spawns on the same worker and
shutdown of a suspended task. Both programs have original and revised
builds on each engine. These edited clients have their own results,
separate from the [unchanged source gate](PERFORMANCE.md).

## When does sharing the thread help?

Each percentage is the median of eight within-block percentage changes
from Unslow pool to Unslow shared thread. Lower costs are better. The
last column instead compares Unslow shared to Tokio shared. The TCP
and Unix stream rows count both endpoints in the measured process.

| Probe | CPU/op | Wall/op | p99 | p99.9 | CPU/op vs Tokio shared |
| --- | ---: | ---: | ---: | ---: | ---: |
| TCP | −56.4% | −40.2% | −41.8% | −40.3% | +4.9% |
| Unix stream | −65.6% | −46.5% | −56.4% | −50.8% | +3.1% |
| Timer | −14.0% | −0.8% | −1.6% | −1.9% | +36.9% |
| Injection | −0.4% | ~0% | −4.1% | +15.1% | +0.4% |
| Chain | +50.6% | +50.6% | +77.0% | +22.7% | +77.5% |
| Lanes | +53.3% | +53.3% | +70.5% | +26.0% | +68.9% |
| Ping | +58.7% | +58.8% | +128.3% | +634.0% | +70.5% |
| Yield | +592.7% | +592.9% | +478.8% | +329.5% | +549.1% |

For TCP the separate process medians for user time fell from 1,608 to
737 ms, system time from 7,111 to 3,092 ms and context switches from
523,079 to 45.5. For yield the extra cost includes a rise in system
time from 3.5 to 62.5 ms despite very few context switches. The
current-thread implementation at this revision defers the entire
adapter when a child self-wakes. A [subsequent experiment](TURNS.md)
retains the immediate yield for an otherwise empty lane and bounds
the extra dispatches when several children are ready. CPU-only chains have little opportunity
to amortize the extra layer between Tokio and Unslow.

[Probe comparisons](results/driver/probes.csv) ·
[256 probe processes](results/driver/probes.jsonl.gz)

## What changes at fixed HTTP rates?

The load generator is **the same stock two-worker Tokio executable** in
all 256 launches. The server changes. A fixed issue rate makes elapsed
time largely a property of the generator. Check CPU per response and
latency from the scheduled arrival. The lower-p99 count shows how often
the shared Unslow server improved on its pool.

| HTTP workload | Requests/s | Connections | Server CPU/request | p99 | p99.9 | Lower p99 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ping | 15,000 | 16 | −25.9% | −7.3% | +3.4% | 5/8 |
| Ping | 60,000 | 64 | −19.1% | +165.4% | +254.7% | 3/8 |
| Echo | 4,000 | 16 | −15.1% | −7.7% | −2.4% | 6/8 |
| Fork | 10,000 | 16 | −9.9% | +58.8% | +0.1% | 4/8 |
| Relay | 10,000 | 16 | +8.5% | −1.1% | +28.6% | 5/8 |
| Downstream | 4,000 | 64 | −18.3% | +0.3% | −0.5% | 4/8 |
| Mixed | 10,000 | 100 | −13.1% | −0.5% | −0.7% | 8/8 |
| Pipeline | 600 | 24 | −0.6% | −18.4% | −24.8% | 6/8 |

At 15,000 requests/s median server system time per ping fell from
20.0 to 14.8 µs, and server context switches per launch from 55,232 to
27,595. At 60,000 requests/s both measures still improved in all eight
pairs. Tail results at that rate varied considerably. The shared
server's p99 ranged from 141 µs to 5.38 ms. Every shared p99 above 1 ms
coincided with p99 start lateness above 700 µs. The client and server
use the same guest. This measures end-to-end exposure, including launch
lateness. It cannot assign every late response to the server scheduler.

Adding the client CPU clock to the server CPU clock gives a paired
median reduction of 8.2% at 15,000 requests/s and 14.9% at 60,000.
Combined CPU and p99 both fell in four of eight lower-rate pairs and
three of eight higher-rate pairs.

Against **Tokio shared** the Unslow shared server used more CPU per
request on seven of eight workload medians, including +4.7% and +7.6%
for the two ping settings and +44.4% for relay. Keep the same-shape
control when considering an application change.

[HTTP comparisons](results/driver/http.csv) ·
[7,270,400 checked responses](results/driver/http.jsonl.gz) ·
[Source and binary digests](results/driver/programs.json)

## Reproduction and accounting

Ubuntu 24.04.4 on eight AMD guest vCPUs, Rust 1.97.1, Unslow runtime
sources at `d5813d4` and Tokio 1.55.0. The staged sources come from
`50f229db`. Two complete cycles of four balanced orders put each
configuration in each position twice. The eight pairs per setting
are descriptive. The reports keep minima, maxima and counts as well
as medians. All rows are retained, including nonzero guest steal ticks
in 37 of 256 probe windows and 61 of 256 HTTP windows.

The probe's CPU and elapsed clocks cover the workload, and its user and
system times and switches cover the whole subprocess. HTTP uses server
process clocks, user and system times and switches around serving. Client
CPU is separate. HTTP raw top-level `user` and `sys` span the whole
subprocess tree. Ratios pair launches by block before taking the median,
so they can differ from a ratio of the two reported medians.

Use Python 3.11 or newer and a checkout containing the pinned Git objects
described in the [inventory](README.md). The first two commands create
the source tree for replay. Skip them if already staged. For new builds
and runs use fresh output paths on Linux from the repository root.

```sh
u=compat/tokio
python3 -B "$u/stage.py" --git "$TOKIO_REPO" target/parity
src=target/parity/source
saved="$u/results/driver"
for suite in probes http; do
    python3 -B "$u/driver.py" report "$src" "$saved" --suite "$suite" \
        --data "$saved/$suite.jsonl.gz" | diff -u "$saved/$suite.csv" -
done

out=target/driver
python3 -B "$u/driver.py" build "$src" "$out"
for suite in probes http; do
    python3 -B "$u/driver.py" collect "$src" "$out" --suite "$suite" \
        --data "$out/$suite.jsonl"
    python3 -B "$u/driver.py" report "$src" "$out" --suite "$suite" \
        --data "$out/$suite.jsonl" > "$out/$suite.csv"
done
```
