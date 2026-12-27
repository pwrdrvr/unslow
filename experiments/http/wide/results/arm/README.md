# HTTP on 32 Graviton3 cores

With a 32-worker server and oha 1.5.0 driving 128 persistent clients,
the longer 64 KiB echo runs used **27% less total CPU per completed
reply, served 34–37% more replies/s and halved p99** on Unslow.
The improvement did not carry over to a Pingora proxy with shared
upstream pooling. Its 32-worker throughput at 20 clients fell by 75%.

This [guest](machine.txt) was a c7g.8xlarge with 32 Arm cores, one
thread per core and Rust 1.100.1. We ran two independently randomized
orders on one build. The [same workload, order seeds and CPU masks](../../README.md)
ran on [Intel](../intel/README.md) and [AMD](../amd/README.md).
Every endpoint here used loopback. No guest steal ticks were recorded.

## Direct HTTP/1.1 on the longer interval

Each process sent 131,072 POSTs and received the echoed body, 8 GiB
each way. Exactly 128 server sockets were accepted in each trial.
The server could use all 32 CPUs. The release of oha used 12 of
those same CPUs. We required all success codes and the expected
response byte count. A separate Hyper client checks individual
request IDs and body contents.

| Metric | Seed 261227323 | Seed 261227324 |
|---|---:|---:|
| Median Tokio → Unslow rate, replies/s | 206,420 → 276,736 | 208,564 → 283,604 |
| Median total CPU per reply, µs | 88.45 → 65.04 | 88.80 → 64.86 |
| Median p99, ms | 1.90 → 0.91 | 1.82 → 0.88 |
| Paired server CPU change | −47.3% | −47.3% |
| Paired client CPU change | +1.1% | −0.1% |
| Paired combined CPU change | −26.8% | −27.4% |
| Paired throughput change | +34.3% | +37.0% |
| Paired p99 change | −51.4% | −51.3% |
| Paired p99.9 change | −31.9% | −18.0% |
| Pairs passing all four limits | 7/8 | 5/8 |

Every matched launch improved combined CPU, throughput and p99
together. Only 11 of 16 had lower p99.9. Its largest increase was
255%. The [four limits](long-screen.csv) passed on process medians
in both orders including every single-pair omission. Paired changes
are [medians of differences within blocks](long-pairs.csv).
The [ordering check](long-orders.csv) splits the data according to
which runtime ran first.

The system time saving was substantial. Summing process time over
the eight launches in each sequence, server system CPU per reply
fell from 43.98 to 22.17 µs and 44.47 to 22.32 µs. Server context
switches per request rose from 0.317 to 0.507 and 0.547. A switch
count by itself gives the wrong direction for the CPU change.

## Other routes, competitors and costs

The initial 8,192-request echo trials were as short as 45 ms.
Their paired median p99 **increased** 20% and 12% even as CPU and
throughput improved. Those observations remain in the
[original comparisons](pairs.csv.gz). The longer echo extension is a
distinct series. Across 25 original uncapped, direct HTTP settings
comparing the two pools, six passed all limits in both sequences
and 14 were losses in both.

| Server on 32 CPUs, 128 clients | Combined CPU | Rate | p99 | Pairs passing all limits |
|---|---:|---:|---:|---:|
| oha upload | −38 / −37% | +52 / +49% | −45 / −34% | 10/16 |
| Hyper upload | −42 / −42% | +64 / +71% | −63 / −69% | 16/16 |
| Hyper echo | −29 / −31% | +33 / +38% | −46 / −46% | 16/16 |
| Hyper basket, eight children | −18 / −17% | +9 / +14% | −12 / −26% | 11/16 |

The 16,384-request oha upload improved CPU, throughput and p99
in all 16 pairs. Several windows were shorter than 100 ms. At
25,000 requests/s with corrected latencies, oha upload used
11–15% less combined CPU. At that same demand echo used 11–14%
less. On a separate four-worker layout with disjoint CPU sets,
upload and echo throughput both fell.

The basket validates and processes eight items, makes a real call
over TCP to a separate in-memory price service and computes the
response. Two controls change the application decision.

* With a disjoint 16-worker server and separate CPUs for the checked
  client and price service, the child-task route saved 14–15% total
  CPU but throughput was flat to −2%. p99.9 rose 20–24%.
* On all 32 CPUs, keeping the stock pool and doing the arithmetic
  [inline](basket.csv.gz) saved 30% combined CPU and raised rate
  about 17% over spawning eight jobs. Try inline work when the small
  pieces do not require independent scheduling.

Changing only the 32-worker Hyper **client** saved 17–19% combined
CPU for echo, while making the same change on the basket route with
children raised CPU 16–17% and lowered throughput 36–40%. The
[separate oha client build](../intel-clients/README.md) was on Intel.

## Connection accounting and the proxy loss

All 1,568 direct trials including long echo accepted one socket per
lane, 182,272 in total. There were 67,584 price connections. This
source revision recorded totals. It cannot establish a minimum call
count for every socket or identify the phase of an origin open.

In 256 Pingora 0.9.1 trials the origin accepted 29,642 connections
for 12,032 persistent downstream lanes. The original shared pool
can open a different number of connections on the two legs.

* With 128 downstream clients and 32 workers, the Tokio build
  opened 128 origin sockets per launch. Unslow opened 394–857,
  10,517 total across 16 launches versus 2,048 on Tokio.
  Throughput fell about 17% and p99 increased 15–19%.
* With 20 clients at the same width, the Unslow proxy opened
  17–81 sockets per launch. Its total CPU per reply fell 12–13%,
  but at 44,000 replies/s it served about a quarter of the stock
  rate. Median p99 rose from roughly 0.18 to 0.76 ms.

The [socket counts](sockets.csv) include warmup and measurement
together. Keep these costs in the result. The [Intel pool-key study](../intel-proxy/README.md)
separates the two phases, on a different machine. In a
[second Graviton3 study](../arm-transfers/README.md#pingora-upstream-reuse)
with a distinct upstream key for each client, all 20 connections on
each leg stayed open for the full test. Unslow still served about
75% fewer replies per second than Tokio at that concurrency.

## Scheduler and replay

Both Unslow worker settings passed all limits in all 12 direct
comparisons on chain, arithmetic, fanout and yield. The small TCP
echo used 27–28% more CPU on the 32-worker pool and delivered
about 48% fewer jobs/s. Each [scheduler comparison](screen.csv.gz)
has fixed jobs, validated outputs and recorded process time.
These TCP messages, HTTP transfers and proxied replies exercise
different applications.

Run `python3 -B experiments/http/verify.py` from the repository root.
The [collection protocol](../../README.md) gives separate commands
for the full grid, [per-pair counts](directions.csv), application
controls and [long echo](long.jsonl.gz). In total the archive has
1,824 HTTP launches with 41,392,128 measured replies and 252 separate
scheduler launches.
