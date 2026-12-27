# Pingora on a 32-vCPU Intel guest

The strongest result after choosing the fastest pool for **each**
runtime was a CPU saving. With a dedicated upstream key per client,
both picked 16 workers. Across **all 16 comparisons at that width**,
Unslow used less total CPU per reply. In each eight-block sequence,
p99 and p99.9 were lower at the median. The throughput gains varied.

The [pinned 32-worker comparison](../intel-followup/README.md) held
up on this new machine as well. It overstates what to expect from
changing a tuned proxy.

## Against the fastest measured stock pool

We chose each runtime's fastest width by median replies per second on
one randomized order seed, scored it on the other, then reversed the
roles. This [analysis](../held-out.csv) followed the first comparisons.
It reuses the same processes. Both seeds ran on this [one guest](machine.txt),
an Intel Xeon Platinum 8488C with 16 physical cores and SMT.

| Upstream key | Scoring seed | Tokio → Unslow workers | Rate, k replies/s | Total CPU/reply | p99 | p99.9 | Pairs passing all limits |
|---|---:|---|---|---:|---:|---:|---:|
| Per client | 261227333 | 16 → 16 | 207.6 → 221.2 | −27.2% | −8.2% | −16.3% | 5/8 |
| Per client | 261227334 | 16 → 16 | 207.9 → 211.4 | −26.5% | −5.7% | −7.4% | 2/8 |
| Shared | 261227333 | 16 → 8 | 214.3 → 199.1 | −27.7% | +7.8% | +27.5% | 1/8 |
| Shared | 261227334 | 16 → 16 | 207.2 → 204.8 | −19.8% | −6.0% | −1.8% | 1/8 |

Each comparison above uses **ratios of process medians**. Total CPU
covers client, proxy and origin. At 16 workers with per-client keys,
the proxy's own CPU per reply fell 38.8% and 37.0% by median of paired
changes. Its system time fell 20.4% and 19.7%, while context switches
per reply rose 0.5% and 3.9%. This is a poor fit for explaining the
CPU saving by fewer context switches alone.

## Identical widths, per-client keys

The table below uses **medians of changes within each block**.
Each cell lists the two eight-block sequences in seed order.
Our [four limits](../../../screen.py) require at least 5% lower
combined CPU per reply, at least 5% higher rate, p99 at most 5%
higher and p99.9 at most 10% higher.

| Workers | Total CPU/reply | Rate | p99 | p99.9 | Individual passes |
|---:|---:|---:|---:|---:|---:|
| 4 | −26.0 / −24.0% | +77.6 / +75.4% | −40.3 / −39.9% | −34.8 / −32.1% | 16/16 |
| 8 | −22.2 / −22.0% | +23.3 / +27.0% | −8.6 / −10.2% | −6.5 / −11.0% | 16/16 |
| 16 | −27.0 / −26.5% | +8.1 / +1.4% | −9.7 / −4.1% | −12.8 / −9.2% | 7/16 |
| 32 | −18.7 / −15.4% | +18.7 / +25.9% | −13.3 / −13.1% | −14.0 / −17.0% | 16/16 |

All three processes ran on one machine. The proxy could run on all 32
logical CPUs, while the load generator and origin each had eight. The
CPU mask stayed fixed as we changed the pool width. Each launch used
the real Pingora 0.9.1 proxy, 128 downstream HTTP/1.1 clients and a
256-byte response. Each client performed eight warmups and 320 timed
requests. We checked **10,485,760 timed responses in 256 launches**.
The host reported zero steal ticks in these windows.

## Keep-alive on both legs

The load generator keeps its 128 HTTP/1.1 connections open across
warmup and measurement. The proxy has its own pool to the origin.

* **Per-client key.** In 125 of 128 launches, all 128 origin sockets
  handled exactly 328 requests each. Three stock launches opened one
  extra socket each, two at 32 workers and one at eight. The primary
  results include them. At 16 workers all 16 matched pairs had exact
  reuse. At 32 workers, all 14 pairs with exact reuse still passed all
  four limits. This subset is a descriptive check conditioned on the
  measured outcome.
* **Shared key.** The origin accepted 16,371 sockets over 128 launches.
  The proxy opened 1,138 of those after warmup, across 86 launches.
  Nine sockets saw at most one call. A shared pool can also open fewer
  sockets than downstream clients. Comparing only the total with the
  client count hides turnover.

[Socket counts](followup-sockets.csv) · [Per-pair checks](proxy-width-screen.csv.gz)
· [Exact-reuse subset](proxy-width-persistent.csv.gz) · [All launches](proxy-width.jsonl.gz)
· [Collection and replay](../../FOLLOWUP.md)

## Separate oha preflight

The client benchmark build on this guest stopped at its
512-request preflight when the number of accepted sockets differed
from the 128 requested. It contributed **zero timed client trials**.
After the proxy runs we repeated the connection check with all four
[binaries](oha-identity.json). At 512 requests the Unslow builds opened
74 and 107 sockets. At 2,048 all four opened 128 but some carried
only one request. At 32,768 all four opened 128 and every socket
handled at least 150 requests. The [12 diagnostic counts](oha-lanes.csv)
are separate from all comparisons.

Each unpaced HTTP/1 task in oha 1.5.0 claims requests from a shared
counter and retains its own connection state. Tasks can exhaust the
counter before another task claims its first request. For the next run
we changed the preflight to use one complete block. Both preflight
and timing retain the same requirement of one accepted socket per lane.
