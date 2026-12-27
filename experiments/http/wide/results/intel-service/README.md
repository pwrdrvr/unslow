# How the basket service responded to offered load

**CPU savings depended on the request rate and how the server
computed the bill.** At 125,000 requests/s, when the handler spawned
eight child tasks, Unslow used less combined CPU in all 16 pairs.
At 50,000 requests/s it cost more in all 16 pairs. With the simpler
inline implementation Tokio used less CPU in all 48 pool comparisons,
including saturation.

We ran the [predefined plan](../../SERVICE.md) on a fresh
[32-vCPU Intel guest](machine.txt). A Hyper server used 16 vCPUs,
the released oha 1.5.0 client used 12 and a separate in-memory TCP
price service used four. Each process had its own CPU set. Each order
triggered JSON parsing and validation, a price lookup over the socket,
eight line calculations, discounts, tax and JSON serialization.
The same server executable runs on either runtime, and oha sends
one fixed basket. These are loopback tests without TLS or storage I/O.

## Matched worker pools

The values in each cell correspond to seeds 261227337 and 261227338.
Changes are ratios of process medians for Unslow versus Tokio. CPU is
combined user and system time across all three processes per reply.
The p99 and p99.9 entries compare medians of process percentiles.
Both paced conditions use latency correction. Every paced process
achieved at least 98% of its target.

| Demand | Handler | CPU | p99 | p99.9 | Pairs meeting limits |
|---|---|---:|---:|---:|---:|
| 50k/s | Eight children | +18.7 / +20.3% | −20.4 / −16.1% | +20.6 / +7.7% | 0/16 |
| 50k/s | Inline | +30.9 / +36.7% | +9.8 / −1.4% | +3.5 / +53.6% | 0/16 |
| 125k/s | Eight children | −8.5 / −7.7% | +36.4 / +28.4% | +1.8 / +51.3% | 5/16 |
| 125k/s | Inline | +13.7 / +14.2% | −54.6 / −47.0% | −9.9 / −8.7% | 0/16 |
| Uncapped | Eight children | −15.2 / −13.7% | −48.5 / −45.4% | +215.2 / +49.5% | 3/16 |
| Uncapped | Inline | +9.9 / +10.8% | −32.8 / −45.7% | +315.2 / +5.6% | 0/16 |

For [paced pairs](service-fixed.csv.gz) both processes must reach 98%
of target. The new runtime must save 5% CPU with p99 up at most 5%
and p99.9 up at most 10%. At [maximum demand](service-screen.csv.gz)
the throughput requirement is instead an increase of at least 5%.

At 125k/s with eight children the median CPU cost per reply changed
from 63.3 / 62.6 to 57.9 / 57.8 µs. Server user time fell from
26.0 / 25.3 to 19.8 / 18.7 µs. Server context switches per 1,000
replies rose from 287 / 277 to 949 / 914. Median p99 rose from
10.5 / 11.6 to 14.4 / 14.9 ms. Both orders had four individual
pairs with lower p99 and four with higher p99.

At 50k/s, the same Unslow handler spent more server user and system
time. In the first order the corresponding costs were 25.2 and
20.4 µs per reply, against Tokio's 19.9 and 14.2. The switch count
increased from 285 to 1,320 per 1,000 replies. The measurements do
not establish why the switch counts or times changed.

## Saturation and application design

With eight children and maximum demand, pooled throughput rose from
194k / 190k to 412k / 373k responses/s. CPU, rate and p99 improved in
every pair, but p99.9 increased in **every pair** as well. The two
orders' p99.9 medians changed from 3.29 / 7.17 to 10.39 / 10.72 ms.
This differs from the [prior checked Hyper client](../intel-followup/README.md),
where all 16 paired runs at 16 workers passed. The earlier client warmed
every connection, sent varied baskets and checked every response body.
The two studies also used different guests. We cannot attribute the
difference to the runtime or the client alone.

Changing the implementation also matters.

* At 125k/s, computing the items inline instead of spawning them saved
  33% CPU on Tokio and 17% on Unslow. On Tokio this raised median p99
  by 80–119%. On Unslow it lowered p99 by 26–27%.
* At saturation, the inline route saved 35–37% CPU on Tokio but
  reduced throughput 16–17%. It saved 17–18% CPU on Unslow. The two
  Unslow orders disagreed about throughput, −25% and +11%.
* With eight children and one event loop per worker, stock Tokio
  served 441k / 420k responses/s using 48.2 / 47.6 µs of combined
  CPU per reply at saturation. Unslow event loops used 52.6 / 52.3 µs
  at 439k / 446k responses/s. Both layouts assign accepted connections
  round-robin. This traffic does not test a persistently hotter client.

## Verification

The [connection records](service-sockets.csv) account for
29,360,128 requests across 384 launches. Each had exactly 128 HTTP
accepts and 128 price-process accepts. Both sets of 49,152 sockets
served multiple calls. The per-socket ranges were 215–515 calls at
50k/s, 424–818 at 125k/s and 473–1,891 at saturation. Every HTTP
reply had status 200. All response byte totals and price-call counts
matched. Six machine-wide steal ticks were recorded across the study.

From `experiments/http` run
`python3 -B -m wide.service wide/results/intel-service --check`.
The verifier reconstructs the two randomized orders and checks the
[medians](service-medians.csv.gz), [paired changes](service-pairs.csv.gz),
[order sensitivity](service-orders.csv.gz), screens and socket counts
against the two raw JSONL files. The console grid reports the median
of paired changes. Those can differ from the ratios of medians above.
