# The eight-worker control changes the echo conclusion

On this 32-vCPU Intel machine, **eight stock Tokio workers delivered
more echo throughput than 32 Unslow workers in 15 of 16 pairs, and
used less combined CPU in all 16.** At equal counts of 16 or 32 workers
the same HTTP application improved on all three of throughput, combined
CPU and p99 with Unslow in every pair. The counts alone are insufficient
to pick a runtime.

For the basket service, 16 Unslow workers beat the 16-worker Tokio pool
in all 16 pairs on the four limits. The simpler stock placement control
used less CPU still. This is a genuine same-body result with room to
tune the application independently of its executor.

## What changed since the first Intel study

We used a [fresh guest and checkout](machine.txt) on the same instance
type, Intel Xeon Platinum 8488C, 16 cores and two logical CPUs per core.
The [first Intel experiment](../intel/README.md) compared pools at the
full width of each CPU mask. Here we varied the number of workers with
the mask held constant. Both executors run the same source in a single
server executable. The new server sets HTTP/1.1 keep-alive explicitly
and records requests per connection on shutdown. As in the primary
study every process starts fresh, with case and execution order
randomized across two independently seeded sets of eight blocks.
[Collection instructions and exact parameters](../../FOLLOWUP.md).

## Same workers, same affinity

![Throughput peaks at eight workers for both servers. CPU time and p99 on the stock pool then rise. The p99.9 ranges overlap.](echo-width.svg)

[Chart data](echo-width.csv) give the low and high across all 16 launches
for each configuration and the two medians. Only the points represent
series medians. The lines span observed values without trimming.

Table entries are [median changes within eight pairs](width-pairs.csv.gz),
first seed / second seed. The final column counts the individual pairs
that passed the [combined limits](width-screen.csv.gz). CPU includes
web, generator and any price process. Lower CPU and latency are better.

| Route and worker count | Combined CPU | Throughput | p99 | p99.9 | Passes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Echo 4 | +4 / +3% | +8 / +9% | −19 / −22% | −3 / +13% | 0/16 |
| Echo 8 | −1 / −1% | −3 / −3% | −3 / −8% | +4 / +12% | 0/16 |
| Echo 16 | −9 / −9% | +10 / +14% | −45 / −50% | −1 / −8% | 13/16 |
| Echo 32 | −9 / −11% | +53 / +53% | −52 / −52% | +12 / −3% | 10/16 |
| Basket 4 | −5 / −5% | +29 / +29% | −33 / −31% | −44 / −43% | 7/16 |
| Basket 16 | −21 / −22% | +22 / +23% | −19 / −18% | −22 / −19% | 16/16 |

* **Echo.** Released oha sends 65,536 requests of 64 KiB on 128
  connections. The generator uses 12 CPUs also available to the server,
  which may use all 32. The fastest tested pooled configuration by
  median rate in both seeds was Tokio at eight, 227–229k replies/s.
  Unslow at eight reached 222–224k. Unslow at 32 reached 210k and cost
  15–16% more CPU than Tokio at eight. At 32 workers per side the
  second seed lost the combined check because the ratio of process
  median p99.9s was 1.112. This differs from the −3% median of paired
  changes above. Keep both summaries.
* **Basket.** The checked Hyper client sends 131,072 requests over
  128 sockets. The processes have 16, 12 and four disjoint CPUs for
  the server, client and TCP price service. The server validates
  input, calls the price service and spawns eight tasks to process
  the reply. At 16 workers we measured 264–267k replies/s for the
  stock pool and 318–326k for Unslow. Going from four workers to
  16 on Unslow increased throughput 62–68% **and** raised CPU per
  reply 21–23%. The four-worker CPU saving at matched width rounded
  to 5%, but neither series cleared the full screen.

## Same workers, different placement

In [two separate series](placement-pairs.csv.gz) with the same counts
and CPU masks, `T` and `U` are full-width pools. `S` and `H` dispatch
accepted connections to one caller-driven event loop per worker with
Tokio and Unslow respectively.

* On echo, changing from T to U increased throughput 46–53% and cut
  combined CPU 8–9%. Changing T to S increased throughput 48–53% and
  cut combined CPU about 8%. H cost 1.4% more than S in both series.
* On the basket route, T to U saved 22% combined CPU and gained
  21–24% throughput. T to S saved 32% and gained 32–34%. H cost
  about 12% more than S.

Every T to U basket pair passed all four limits, as did every T to S
basket pair. See the [full screen](placement-screen.csv.gz). Each
placement keeps connections attached to workers, which can be a
liability if one connection does disproportionate work. This traffic
does not measure that risk.

## Connection reuse

All 320 width and placement trials used exactly 128 accepted HTTP/1.1
sockets each. Across 24,576 oha sockets the server recorded 214 to 2,087
calls per connection. On the 16,384 basket sockets and their 16,384
persistent connections to the price process it recorded exactly 1,032
calls per socket including eight warmups. None of these sockets served
just one request. All 29,360,128 measured replies are included.

## Pingora with 32 workers

At 128 clients, the same-body [Pingora proxy](../../../proxy/README.md)
also improved. First we used the default upstream pool and the two
original seeds with 32,768 requests and 256-byte replies. Total CPU
fell 8.3% and 8.6%, throughput rose 16.5% and 18.5%, and p99 fell
12.2% and 13.3%. All 16 pairs improved in these three measures and
15 passed the [four limits](screen.csv.gz). This was the only
repeated win among 20 proxy comparisons at one, eight and 32 workers.
Seventeen comparisons lost twice.

The separate [policy control](upstream-pairs.csv) kept the pool at
32 workers and measured 40,960 replies per launch. The two seeds
compare each runtime with and without an upstream key unique to each
client. The proxy can use all 32 processors. The client and origin
have eight CPUs each.

| Downstream sockets | Upstream key | Combined CPU | Throughput | p99 | Passes |
| ---: | --- | ---: | ---: | ---: | ---: |
| 20 | Shared | −9 / −9% | −8 / −9% | +43 / +43% | 0/16 |
| 20 | Per client | −18 / −17% | +3 / +3% | +15 / +16% | 2/16 |
| 128 | Shared | −8 / −8% | +20 / +15% | −13 / −13% | 11/16 |
| 128 | Per client | −16 / −15% | +19 / +21% | −15 / −15% | 16/16 |

All 16 per-client Unslow processes at 128 clients opened exactly
128 upstream sockets at warmup and zero after it. The origin counted
328 calls on **each** socket, including eight warmups. Twelve stock
processes met the same condition. Across the four exceptions, stock
opened five extra sockets in total including three after warmup. All
16 pairs appear above. The [12 exact-reuse pairs](upstream-persistent.csv.gz)
also passed every joint check. Their paired median throughput gains
were 19% and 21%. This is a sensitivity check selected by observed
reuse, which can itself change with the scheduler. See
[all opens](upstream-counts.csv), [the full screen](upstream-screen.csv)
and [both proxy legs by configuration](followup-sockets.csv).
In the shared pool, even an exact socket count does not identify a
one-to-one client mapping.

This stronger result on Intel did not generalize to the first
[AMD host](../amd/README.md) with the shared pool. The AMD build
preceded the new counters. We do not combine hosts or infer an
architecture effect from their difference.

## Reproduce

[This revision](https://github.com/pwrdrvr/unslow/tree/9d0eb763ea58a758ff4e1f5682ee09c1b5129f11/experiments/http)
has the collector and locked applications. After building as in the
[follow-up method](../../FOLLOWUP.md), the default proxy series also
uses `bash experiments/http/wide/stages.sh proxy SEED` with
`261227321` and `261227322`. The host time limit left insufficient
room to build a separate oha client from source. These data include
the published oha release and the checked client. All scheduled
placement, width, proxy and upstream series completed.

From `experiments/http`, use Python 3.11 or later to verify the
retained evidence. The proxy replay also
checks handle types, runtime flavors and actual worker counts.

```sh
set -eu
d=wide/results/intel-followup
python3 -B -m wide.width "$d" --placement --check
python3 -B -m wide.width "$d" --check
python3 -B -m wide.figure --check
python3 -B -m wide.replay "$d" --stages proxy --check
python3 -B -m wide.upstream "$d" --check
python3 -B -m wide.proxy_width "$d" --initial --check
python3 -B -m wide.audit "$d" --followup width placement proxy upstream --check
```
