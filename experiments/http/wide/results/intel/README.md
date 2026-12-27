# When the HTTP service improved on 32 Intel vCPUs

**The clearest win was 64 KiB streamed echo under high demand.** An
independent oha 1.5.0 process sent 131,072 requests over 128 HTTP/1.1
connections. Only the server's executor changed. Unslow served about
225,000 requests/s against 155,000–157,000 for Tokio. The two processes
together used less CPU per reply. Every pair had higher throughput, lower
total CPU and lower p99. Three pairs had higher p99.9.

This is an AWS c7i.8xlarge with an Intel Xeon Platinum 8488C, **16 cores
with SMT**, Ubuntu 24.04.5 and Rust 1.100.1. The client ran on 12 CPUs
also available to the 32-worker server. Both used loopback. These results
include contention with the load generator. The [machine and source
pin](machine.txt) and [experiment design](../../README.md) give the
CPU masks and number of connections for every setting.

## A longer follow-up to a surprising result

The original 8,192-request test took roughly 49–129 ms per process. It
found 79–108% higher throughput. **That overstates the advantage on
longer transfers.** We kept the executable, architecture, masks, load
generator, concurrency and body the same and multiplied the count by 16.
The follow-up used two new randomized orders on the same host. The
longer measurements took roughly 0.6–0.8 seconds and transferred 8 GiB
in each direction per process.

| 131,072 requests per process | Seed 261227323 | Seed 261227324 |
| --- | ---: | ---: |
| Median Tokio → Unslow requests/s | 156,817 → 225,529 | 155,239 → 225,648 |
| Median Tokio → Unslow p99 | 2.66 → 1.47 ms | 2.78 → 1.45 ms |
| Paired rate change | +43.1% | +44.6% |
| Server CPU per reply | −17.3% | −17.4% |
| Client CPU per reply | +3.6% | +5.2% |
| Combined CPU per reply | −7.4% | −6.5% |
| p99 | −46.2% | −47.6% |
| p99.9 | −23.7% | −14.5% |
| Pairs passing all four limits | 6/8 | 6/8 |

The [absolute medians and paired changes](long-pairs.csv) answer
different questions. The second p99.9 ratio of process medians was
0.975 despite a median paired change of −14.5%. The largest individual
p99.9 regression was 32.5%. Both [overall screens](long-screen.csv)
still passed after omitting any one block and among pairs without guest
steal. All four metrics favored Unslow in the median whether the changed
server [ran earlier or later](long-orders.csv). All 32 processes opened
128 connections each. The raw records retained one guest steal tick in
73,842. The follow-up was selected after inspecting the short runs.

## Where that conclusion changes

The [initial archive](pairs.csv.gz) covers 1,788 process groups, including
31,260,672 HTTP responses and 252 non-HTTP scheduler launches. It used
seeds 261227321 and 261227322. Among **25** maximum-demand HTTP settings
comparing Unslow and Tokio pools directly, seven won the [combined
screen](screen.csv.gz) in both runs, eleven lost both, three were within
the other band both times, and four changed classification. The two
fixed-demand settings and the longer follow-up are separate.

| Changed endpoint, paired effects | Total CPU | Rate | p99 | Pairs meeting all limits |
| --- | ---: | ---: | ---: | ---: |
| 32-worker server, checked 64 KiB echo | −19.1 / −19.3% | +103 / +117% | −69 / −68% | 16/16 |
| 32-worker server, checked 64 KiB upload | −21.2 / −22.0% | +106 / +91% | −71 / −64% | 16/16 |
| 16-worker server, disjoint, basket with eight children | −23.6 / −22.6% | +23 / +18% | −26 / −19% | 16/16 |
| 16-worker server, disjoint, same basket inline | +6.5 / +7.7% | +47 / +44% | −26 / −27% | 0/16 |
| 32-worker checked client, 64 KiB echo | −12.1 / −13.2% | +94 / +104% | −55 / −59% | 16/16 |
| 32-worker checked client, 1 MiB echo | −6.3 / −6.7% | +14 / +12% | −13 / −13% | 8/16 |

* At only 25,000 echo requests/s from oha, combined CPU **rose 19–20%**
  and p99 fell 50–52%. The server with all 32 CPUs is an expensive
  choice at this demand. With 16 disjoint server CPUs, the checked
  64 KiB echo saved 8–9% combined CPU and throughput fell around 2%.
* With the same four-worker setup as the small guest, the basket
  spawning eight children cut combined CPU 18% and increased rate 30–32%,
  but p99.9 went up over fourfold in both runs. Changing the calculation
  to [inline work](basket.csv.gz) on pooled Tokio saved 29% combined CPU
  and raised throughput 52–53%. At 16 disjoint server CPUs, the same
  edit saved 40% CPU but throughput fell 30–35%.
* With the 32-worker checked client, downloads ran faster but the
  basket cost 35–36% more total CPU. With the 32-worker server, downloads
  cost 13–14% more combined CPU. Benefits on echo do not extend to every
  direction of traffic.
* A stock Tokio event loop per worker also improved throughput and CPU
  on the shared upload and echo and the split child-task service. On
  that service, sharded Tokio saved 32–33% combined CPU relative to
  pooled Tokio. Compared with the same sharded layout on Tokio, sharded
  Unslow spent about 10% more total CPU. The results do not establish
  that any one scheduling mechanism caused the gains.

In the separate full-machine job suite, chain, compute, fanout and
yield beat stock in every pair at both reserve factors. Injection and
small TCP echo lost in both rounds. Polling 128 workers on a 32-CPU
target did not consistently improve on 32 workers. Those fixed-job
results do not measure an HTTP request.

The image lacked CMake. Pingora's `libz-ng-sys` dependency could not
build, so there are **no proxy measurements from this host**. This
failure did not affect the other executables. The separate
[eight-vCPU run](../../../proxy/README.md) tested both Pingora paths.

## Verify

Use Python 3.11 or newer under `experiments/http`. The primary server
binary and upstream benchmark were built at `e029518`. The extra
[collector](../../long_echo.py) changes only the oha count and trial
orders using that build. Both sets use the same server and oha digests.

```sh
python3 -B -m wide.replay wide/results/intel --check --stages server traffic jobs client
python3 -B -m wide.effects wide/results/intel --check --stages server traffic jobs client
python3 -B -m wide.confirm wide/results/intel --check
python3 -B -m wide.audit wide/results/intel --without-proxy --check
```
