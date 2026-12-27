# HTTP and scheduler trials on 32 AMD cores

An independent oha 1.5.0 process sent 64 KiB POSTs to the streaming
echo route. We checked the status and response byte totals. Across 16
randomized pairs at maximum demand, **every Unslow server delivered more
requests per second with lower combined CPU and lower p99** than the
same-width Tokio server. Three pairs had higher p99.9, including one
increase of 129%. A separate checked client and a basket application
also found gains. The same change lost on some routes and CPU layouts.

This is one AWS c7a.8xlarge with an AMD EPYC 9R14, 32 guest cores with
one thread each, Ubuntu 24.04.5 and Rust 1.100.1. The [machine record](machine.txt)
pins the exact source. [Placement and trial order](../../README.md) are
the same as on [Intel](../intel/README.md), whose 32 logical CPUs
share 16 physical cores. Keep the results separate. Both use loopback.

## Longer oha echo

Each process handled 131,072 replies, or 8 GiB of body bytes each way,
on exactly 128 HTTP/1.1 connections. The server had 32 workers on 32
CPUs. The client used 12 of those CPUs. There were zero recorded guest
steal ticks in 94,542 across the 32 launches. The launcher used the
same 16× extension first tried on Intel. In this case the original
8,192-request runs understated the difference.

| Metric | Seed 261227323 | Seed 261227324 |
| --- | ---: | ---: |
| Median Tokio → Unslow replies/s | 117,859 → 177,724 | 118,572 → 177,350 |
| Median Tokio → Unslow p99 | 2.55 → 1.43 ms | 2.57 → 1.43 ms |
| Paired throughput change | +50.8% | +47.5% |
| Server CPU per reply | −19.1% | −21.7% |
| Client CPU per reply | +12.8% | +12.1% |
| Combined CPU per reply | −4.96% | −6.44% |
| p99 | −43.7% | −42.7% |
| p99.9 | −26.0% | −20.2% |
| Pairs passing all four limits | 4/8 | 6/8 |

Changes are [medians within pairs](long-pairs.csv). Both
[launch orders](long-orders.csv) favored Unslow on all four median
changes. The stricter [screen](long-screen.csv) compares ratios of
process medians and requires at least 5% less combined CPU. The first
series narrowly missed that cutoff at 0.95025. The second passed,
including every omission of one pair. Measured windows ran 0.73–1.15 s.

Using summed times and counts across all 16 pairs, server system time
fell from 63.53 to 51.01 µs/reply while client system time rose from
46.05 to 53.07. Server switches per reply rose from 0.236 to 0.825.
Counting switches alone predicts the wrong direction for server CPU
here. These counts do not identify which syscalls changed.

## What else worked

The initial two seeds completed 2,044 launches including 37,197,824
HTTP replies and 252 separate scheduler trials. Among 25 uncapped,
direct HTTP settings comparing the same two pools, three passed all
limits in both rounds and ten lost in both. The [full record](pairs.csv.gz)
includes the other settings and [individual counts](directions.csv).

| Checked client, server allowed on all 32 CPUs | Combined CPU | Rate | p99 | Pairs passing all limits |
| --- | ---: | ---: | ---: | ---: |
| 64 KiB echo | −11 / −11% | +13 / +25% | −16 / −15% | 12/16 |
| 64 KiB upload | −15 / −16% | +11 / +10% | −12 / −21% | 12/16 |
| Basket with eight child tasks | −19 / −19% | +26 / +18% | −9 / −11% | 16/16 |

Each basket transaction checks the input, calls a separate in-memory
price service over persistent TCP and computes the result. The pricing
process ran on four CPUs, also available to the server. There are two
important controls.

* Giving the processes disjoint CPU sets (16 server, 12 client, four
  pricing) still saved 20% combined CPU on the child-task route, but
  throughput changed +1% and −3%. The larger gains in this layout
  on Intel did not reproduce here.
* On the shared layout, running the arithmetic [inline](basket.csv.gz)
  on pooled Tokio saved about 26% combined CPU and improved throughput
  8–11% against that same pool spawning children. Keeping the children
  and using one stock event loop per worker saved 31–32% total CPU.
  Both are useful application controls when the handler may change.

At 25,000 requests/s the oha echo combined cost changed −0.4% and
+1.2%. Switching the 32-worker checked client instead of the server
made 1 MiB echo 10–15% faster at 1.5–3% **more** total CPU. Download on
the 32-worker server driven by oha cost 9–12% more in total.

## Pingora and TCP

[The socket counts](sockets.csv) show 182,272 accepted sockets on the
direct routes for 182,272 planned client lanes across the main and
longer tests. Pingora opened 33,403 sockets to its origin for 12,032
persistent downstream connections across 256 launches. These measurements
predate the callback that separates warmup and timed upstream opens.
The 32-worker pooled proxy with 128 downstream sockets saved 14–16%
combined CPU, while throughput fell 3–9%. With 20 clients the same
change cut throughput 58–60%. Do not use the direct echo result to
predict performance through a proxy.

The separate fixed-job cases for chain, compute, fanout, yield and
injection passed the four limits in all 12 comparisons for both reserve
settings. The small TCP echo in that suite lost for both settings in
both rounds. All [verdicts](screen.csv.gz) retain the same work counts.

## Verify

From `experiments/http` with Python 3.11 or later, run the following.
The [full method](../../README.md) includes fresh collection.

```sh
python3 -B -m wide.replay wide/results/amd --check
python3 -B -m wide.effects wide/results/amd --check
python3 -B -m wide.confirm wide/results/amd --check
python3 -B -m wide.audit wide/results/amd --check
```
