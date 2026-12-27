# Running the actual oha client

**[The 32-vCPU repeat](../wide/results/intel-clients/README.md) changed
the throughput result.** In 96/96 matched upload, download and echo
pairs at 64 KiB, the Unslow client finished sooner and used more total
CPU. Every accepted socket was reused. The three-worker comparison
below ran with separate client and server CPU masks.

The [oha 1.5.0 source](https://crates.io/crates/oha/1.5.0) ran on Unslow
with a change to the manifest alone. In the multi-thread cases **the
client was usually slower**. In the one-thread download test p99 fell 14%
and p99.9 fell 37% while throughput was within 1%.

This is a client-side test. The server is fixed on Tokio with four workers.
For the separate question of running the server on Unslow with an external
release of oha, see [server results](../README.md).

## What changed

[build.py](build.py) checks the crate SHA-256, extracts the application
sources and builds two locked dependency graphs. Its direct `tokio` name
means either Tokio 1.55.0 or the local Unslow package with `full`. The
rest of the packages match across the two graphs. A library that names
stock Tokio keeps its own dependency and scheduler calls.

| Pair | Entry attribute | Builder workers on this guest |
| --- | --- | --- |
| T, U | Original `#[tokio::main]` | 3, 12 |
| T3, U3 | `#[tokio::main(worker_threads = 3)]` | 3, 3 |
| T1, U1 | `#[tokio::main(flavor = "current_thread")]` | One caller each |

The first pair keeps the entire Rust source unchanged. The two controls
change only this attribute, identically on both sides. The default
Unslow builder allows reserves. All 12 workers, coordinator and driver
share three allowed vCPUs. T3 and U3 compare explicit matched widths.
Each one-thread client uses one CPU. A separate binary built with the
same dependency and attribute records the handle type, reported worker
count and whether a scheduled task sees an Unslow worker. The
[identity record](results/identity.json) includes source and executable
digests. Those diagnostics run outside the timed oha process. They do
not identify the placement of every library task.

## Results

Median percentage changes within eight blocks. Each row compares U3
with T3 under maximum demand. Higher rate is better. Total CPU includes
the other processes. The [raw records and replay](results/) retain
352 launches and 6,209,536 successful HTTP requests.

| Route | Client CPU | Total CPU | Rate | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Echo 64 KiB | +5.7% | +6.2% | −7.0% | +50.9% | +27.2% |
| Echo 1 MiB | +1.9% | +2.6% | −3.9% | +45.1% | +28.9% |
| Upload | −0.1% | +0.7% | +0.6% | +69.7% | +47.5% |
| Download | +2.7% | +4.5% | −7.8% | +85.6% | +112.3% |
| Inline basket | +2.7% | +4.2% | −6.6% | +89.9% | +82.9% |
| Eight child tasks | +10.6% | +7.1% | −6.8% | +57.7% | +20.1% |

All six default and six explicit three-worker comparisons had a loss
under the [joint limits](results/screen.csv). With a fixed 25,000
requests/s, U3 spent 24–35% more client CPU than T3 across the four
paced routes. The caller-driven download result does not generalize to
all transfers. For example, single-thread upload rate fell 7.2%.

## Reproduce

Use the [same Linux setup](../METHODS.md) with Python 3.11+, pkg-config
and development libraries required by oha. Run the collector from a
clean checkout. The build stages inputs under `target` and refuses to
replace an existing client build. Each request must have HTTP status
200. The collector checks request counts and total bytes, records CPU
and context switches with `getrusage`, and checks that the executable
hashes do not change. Unlike the [checked client](../src/application.rs),
oha does not compare each response byte to an oracle.

```sh
set -eu
cd experiments/http
python3 -B -m oha.clients replay oha/results --check
cargo build --release --locked
curl -fsSL https://static.crates.io/crates/oha/oha-1.5.0.crate -o target/oha.crate
python3 -B oha/build.py target/oha.crate
dest=target/data/clients
mkdir -p "$dest"
cp target/clients/identity.json "$dest"
for panel in client-3 client-1 client-paced
do
  python3 -B -m oha.clients "$panel" "$dest/$panel.rows"
  gzip -n9 "$dest/$panel.rows"
done
python3 -B -m oha.clients replay "$dest"
```
