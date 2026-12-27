# Pingora HTTP/1.1 reverse proxy

A real [Pingora 0.9.1](https://docs.rs/pingora-runtime/0.9.1/pingora_runtime/)
proxy forwarded 2,560,000 checked responses across 128 trials. At four
workers the pooled Unslow build spent less CPU per response. It also
delivered fewer responses per second and had higher p99 in both runs.

The [32-worker Intel follow-up](../wide/results/intel-followup/README.md#pingora-with-32-workers)
found all three measures improved at 128 clients. With 20 clients p99
still went up. Both the upstream pool and the current runtime in the
callback are verified separately.

## How much code changed?

[build.py](build.py) checks the digest of the published `pingora-runtime`
crate. It changes the Cargo dependency behind the name `tokio` in that
crate and the test binary. The Rust source of `pingora-runtime` stays
byte-for-byte unchanged. We compare [two](T.lock) [locks](U.lock)
and verify identical versions and checksums for the other packages.
Both executables include Tokio 1.55.0. Pingora's core and proxy keep
their own dependencies on stock Tokio for sockets, readiness, timers,
channels and any fully qualified scheduler calls.

The Unslow proxy uses the builder options from `860c4d2`. The origin and
load processes use the earlier `3e1dd6d` Hyper executable. Its SHA-256
matches the second server study. The commands below use the current
checkout for both peers. To replay the original peer revision, build
`3e1dd6d` as in [methods](../METHODS.md) and copy the resulting binary
to `target/release/unslow-http` after the application build.

The [proxy](main.rs) sets Pingora's `work_stealing` flag to choose
its pool or current-thread runtime path. This flag chooses a builder.
It cannot add work stealing to Unslow. On the first `upstream_peer`
call in every process we check the actual handle type, runtime flavor
and worker count. In the Unslow build we also require a current Unslow
worker. These assertions run in warmup. This verifies the callback
path without claiming that all dependency tasks changed executor.

## Results on eight vCPUs

The proxy used either CPU 0 or CPUs 0–3, the client used 4–5 and the
origin used 6–7 on the [same Linux guest](../METHODS.md). A fresh
process of each kind ran in each trial. The Hyper client opened 20
persistent HTTP/1.1 connections to the proxy and warmed each eight
times before the barrier. It then checked 20,000 responses of 256
bytes each, including sequence and body. The upstream process had
to receive all 20,160 requests. The proxy could reuse connections to
the origin independently of its 20 client connections. Origin accepts
ranged from 14 to 178 per trial. Some settings incurred additional
connection setup. The original measurements include that cost and
cannot separate opens during warmup from those in the timed window.
There is no TLS. Each trial ends with a clean proxy SIGTERM exit.

| Configured workers | Tokio pool | Unslow pool | Tokio current threads | Unslow current threads |
| --- | ---: | ---: | ---: | ---: |
| 1 | 20 | 14–20 | 20 | 20 |
| 4 | 20 | 18–89 | 63–178 | 46–99 |

These are **upstream** accepted socket counts across both original
seeds. Across 128 launches the origin accepted 5,387 connections for
2,580,480 requests including warmup. The client side opens exactly one
HTTP/1.1 connection per lane. A later [connection audit](../KEEPALIVE.md)
separates the two legs and measures warm and timed opens separately.

The table compares pooled Unslow with the stock pool. Values are
median changes across eight paired blocks in each run. Total CPU
includes the proxy, load generator and origin. Higher rate is better.

| Seed | Workers | Proxy CPU | Total CPU | Rate | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 261227811 | 1 | +27.5% | +26.1% | −21.4% | +26.1% | +48.3% |
| 261227812 | 1 | +24.3% | +17.8% | −19.6% | +33.7% | +43.1% |
| 261227811 | 4 | −23.9% | −14.1% | −10.5% | +31.0% | +83.4% |
| 261227812 | 4 | −17.9% | −9.1% | −8.0% | +29.5% | +64.8% |

With just one worker, switching Unslow from the pool to the
current-thread path increased throughput 30–36% and reduced combined
CPU 22–24%. Stock Tokio's own current-thread path still delivered about
9–10% more requests/s than Unslow's. At four workers, the two current-thread
setups had similar combined CPU and the Unslow one had 13–15% lower
paired p99. See [all contrasts](results/pairs.csv) and
[limits and sensitivities](results/screen.csv). `T/U` are the two
pools and `S/H` are the current-thread paths for Tokio and Unslow.
These short trials had 13 guest steal ticks across 67,295 ticks.
We retained every launch. No migration counts are inferred from switches.

## Reproduce

Run on Linux with a Rust toolchain, Python 3.11+, taskset and Pingora's
build prerequisites. Checking the archive needs only Python. The first
command after changing directory verifies all the recorded requests,
orders, binary identities and summary files. `proxy.trial` smoke-tests
all eight combinations. Two independent seeds randomize width order,
configuration labels and balanced row order. In each group of four
blocks every configuration occupies every position once and every
directed neighbor occurs once.

```sh
set -eu
cd experiments/http
python3 -B -m proxy.matrix proxy/results --check
cargo build --release --locked
curl -fsSL https://static.crates.io/crates/pingora-runtime/pingora-runtime-0.9.1.crate -o target/runtime.crate
python3 -B proxy/build.py target/runtime.crate
python3 -B -m proxy.trial
mkdir -p target/data/proxy
for seed in 261227811 261227812
do
  path=target/data/proxy/$seed.jsonl
  python3 -B -m proxy.matrix "$path" --seed "$seed"
  gzip -n9 "$path"
done
python3 -B -m proxy.matrix target/data/proxy
```
