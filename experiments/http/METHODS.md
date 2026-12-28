# How to reproduce the HTTP experiments

These commands are for the Linux x86-64 measurements. Allow cores numbered
0 through 7 in the guest. Use an otherwise quiet machine. Both peers are
ordinary processes bound to loopback. The price service runs in a third
process. No TLS, external host, persistent database or disk I/O is involved
in the request path.

## Program and environment

The first executable came from the [original HTTP source](https://github.com/pwrdrvr/unslow/tree/2350dbedd1ac444896fe954d6a63e92464b10ed7/experiments/http).
The [second build](https://github.com/pwrdrvr/unslow/tree/3e1dd6de37881b218e8e30a89288b263caba5903/experiments/http)
adds the per-thread placement control. Both use the executor at `26ab6fb`
and the same locked Tokio 1.55.0 and Hyper 1.13.1 libraries. Both arms
in a pair always run the same executable. The separately rebuilt load
generators have [their own comparison](oha/README.md).

- One shared Linux guest, eight virtual CPUs reported as AMD EPYC,
  Ubuntu 24.04.4, Linux 7.0.0-44-generic, Rust 1.97.1, LLVM 22.1.6.
  The guest exposed eight core IDs. Host placement is unknown.
- The web process could run on CPUs 0–3, the load process on 4–6 and the
  price service on 7. The one-thread `caller` panel used 0, 4 and 7.
  Each process shares its allowed CPUs with its own control and I/O threads.
  The OS can move threads within the mask.
- Multi-thread builders set the worker count explicitly to the size of
  the mask. Unslow therefore used one worker per allowed CPU with no reserve
  workers. Its coordinator and separate Tokio I/O thread are included in CPU.
  The single-thread variants drive readiness on the calling thread.
- The placement experiment starts a current-thread runtime per worker. A
  separate accept loop passes each accepted socket to the next runtime in
  round-robin order. It removes the original registration with `into_std`
  and registers the socket on that runtime with `from_std`. Client lanes
  connect on their assigned runtime. The fixed assignment can leave one
  worker responsible for a hot connection while others go idle.
- The price service always uses one stock Tokio worker. Each web connection
  opens a persistent TCP connection to that service on the two basket routes.
  Only the request and response frames pass over that connection. All arms
  apply the same discount and tax rules.

## Build and run

Start at the repository root. The archived source avoids accidentally
benchmarking a later runtime. The two application executables have different
hashes. Use a fresh destination for each collection.

```sh
set -eu
mkdir -p experiments/http/target/stage
for rev in 2350dbe 3e1dd6d
do
  dst=experiments/http/target/stage/$rev
  mkdir "$dst"
  git archive "$rev" Cargo.toml Cargo.lock src examples experiments/http |
    tar -xf - -C "$dst"
  (
    cd "$dst/experiments/http"
    cargo test --locked
    cargo clippy --locked --all-targets -- -D warnings
    cargo build --release --locked
  )
  cp "$dst/experiments/http/target/release/unslow-http" "experiments/http/target/$rev"
done
cd experiments/http
curl -fsSL https://github.com/hatoo/oha/releases/download/v1.5.0/oha-linux-amd64 -o target/oha
echo '2f866e7f941e7ea849e0b66ea93c94180d1449e3700c3939858659fe1c4d0614  target/oha' | sha256sum -c -
chmod +x target/oha
```

Collect from `experiments/http`. Pass `--smoke --blocks 1` with a
separate output path for a quick work check. The replay rejects smoke
rows in a timing file. The original runner belongs to `2350dbe`.
`3e1dd6d` added `web4` and `load3`, `df7a2d8` added the next four
panels, and the final runner added `sustained`. The latest runner can
replay the earlier plans without any conversion.

```sh
set -eu
mkdir -p target/data/placement
for p in oha pool paced caller
do
  python3 -B run.py "$p" "target/data/$p.rows" --binary target/2350dbe
  gzip -n9 "target/data/$p.rows"
done
for p in web4 load3 caller oha external steady long-web long-load sustained
do
  python3 -B run.py "$p" "target/data/placement/$p.rows" --binary target/3e1dd6d
  gzip -n9 "target/data/placement/$p.rows"
done
python3 -B screen.py target/data
python3 -B screen.py target/data/placement --panels caller oha web4 load3 external steady long-web long-load sustained
python3 -B calls.py target/data/placement/calls.csv --binary target/3e1dd6d
```

The syscall diagnostic uses `strace 6.8 -f -qq -c` with the allowlist
in [calls.py](calls.py). It traces one peer at a time in a fresh process.
Each result covers startup, warmup, 512 measured requests and teardown.
All request checks still apply. Tracing can change the frequency of waits,
so its counts describe these short diagnostics only. The timing trials
used no tracer.

## Check the archived data

Replay with Python 3.11 or later. No compiler or server is needed.

```sh
cd experiments/http
python3 -B -m unittest
python3 -B screen.py results --check
python3 -B screen.py results/placement --check --panels caller oha web4 load3 external steady long-web long-load sustained
python3 -B report.py
python3 -B report.py results/placement --panels web4 load3 external steady long-web long-load sustained
```

## What each process does

The Hyper client starts one lane per connection, runs eight warmup exchanges
in each lane and waits at a barrier. Coordinated start and stop signals
bracket the measured loop. A lane sends one HTTP/1.1 request, consumes the
whole response and then sends its next request. There is no pipelining.
Client timing includes the release and end barriers. Each request timer
starts before building the HTTP request and ends after validating the last
response byte. Percentiles use the nearest rank within a process.

[Keep-alive checks](KEEPALIVE.md) use the server's actual accept
counter. For direct HTTP every timed run must have as many accepted
sockets as configured lanes. The same check applies to the TCP price
service. Later collectors also record minimum and maximum completed
calls per connection and the number serving at most one request.
The proxy has a separate pool of upstream connections.

The released [oha 1.5.0](https://github.com/hatoo/oha/releases/tag/v1.5.0)
program runs with `--no-tui -j -c LANES -n JOBS`, a POST body from `-D`
when needed, and otherwise a GET. Its process lifetime includes connection
setup and teardown. The rate and percentiles come from its JSON summary.
The CPU cost covers the whole process. With an offered rate the invocation
adds `-q RATE --latency-correction`. These runs use the external program's
corrected latency semantics. In the fixed-count tests the clock starts
at [actual enqueue after the timer wakes](DEMAND.md#a-limitation-of-the-offered-rate-tests).
It includes connection backlog but omits producer lateness before
enqueue. Avoid comparing absolute latency between
different generators or pacing modes. The early runner retained only p50,
p99 and maximum from oha. The longer `sustained` follow-up and rebuilt
client runs also retain the p99.9 field.

The HTTP server and the price service use process-wide `getrusage`.
For the checked client the server windows include the barriers, control
messages and a small amount of idle time while the controller waits for
the client. For the external generator the windows bracket the subprocess.
The control process itself is excluded. The price process is always
included in combined CPU when used. There is no subtraction of an idle
estimate. The raw records retain user time, system time, voluntary and
involuntary switches for each peer. The host-wide guest steal deltas span
the request loop, use all CPUs, and can miss short interruptions.

## Pairing and controls

The first letter in each two-letter code denotes the web server, the second
the client. `T` and `U` are stock Tokio and Unslow. In `caller` they both
use single-thread builders. In other panels they use ordinary pools.
`S` and `H` denote the per-thread Tokio and Unslow layouts respectively.
`O` is the released oha executable.

| Panel | Executable | Comparison |
| --- | --- | --- |
| `pool` | First | TT, UT, TU, UU over four server and three client CPUs |
| `caller` | Both, separate runs | The same four choices over one CPU per peer |
| `oha` | Both, separate runs | TO and UO, two balanced orders, maximum demand |
| `paced` | First | TO and UO at 4,000 requests/s, 8,192 requests on echo, quote and fork |
| `web4` | Second | TT, UT, ST, HT with a fixed stock client |
| `load3` | Second | TT, TU, TS, TH with a fixed stock server |
| `external` | Second | TO, UO, SO, HO under maximum demand |
| `steady` | Second | Same four choices at 25,000 requests/s, 16,384 requests on echo, upload, quote and fork |
| `long-web` | Second | Three times the `web4` request counts for all routes except download |
| `long-load` | Second | Three times the `load3` request counts for both echo sizes |
| `sustained` | Second | Three times the requests in `steady` at the same offered rate |

Every trial starts new processes. Eight blocks use two cycles of balanced
orders. With four choices each choice appears twice in each position.
Each directed pair of different choices occurs twice as neighbors. With two
choices each goes first four times. Route order rotates with the block.
Changing the apparent position in an order can change a result. Every
scheduled run is retained, including trials with nonzero steal.

### Reading the two reports

- `pairs.csv` shows two absolute medians across processes. `change_pct` is
  the median of **eight within-block percentage changes**. These are
  different summaries. If any reference value is zero the ratio is blank.
  `better` counts higher request rates or lower costs and latencies.
  Neither a count nor a median establishes statistical significance.
- `screen.csv` applies the existing [pool thresholds](../../scripts/results.py)
  to ratios of process medians. The CPU numerator includes **all** endpoints.
  More than 5% extra CPU, 5% lower rate, 5% higher p99 or 10% higher p99.9
  triggers a loss. A win requires at least 5% less CPU and 5% more rate
  within both latency limits. The report includes individual verdicts as
  counts, eight leave-one-block-out checks and a sensitivity check on pairs
  with zero measured steal. The screen covers the checked Hyper client and
  the separately rebuilt oha clients at maximum demand. Fixed-rate panels
  have a throughput cap and are excluded.
- A price lookup, a stream and a download involve different work. Compare
  ratios within a route, keeping payloads, checks, versions and demand
  fixed. The two quote routes deliberately compute the same business result
  with different task structure.
