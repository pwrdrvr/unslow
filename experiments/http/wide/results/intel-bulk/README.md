# Eight GiB transfers on 32 Intel vCPUs

**At 32 workers the upload and echo advantages held over longer transfers.**
In 64 of 64 matched pairs across two clients, Unslow used less combined
CPU per reply, increased throughput and lowered p99. The same server
downloaded faster in 32 of 32 pairs but used more CPU in all 32.

**Worker count changed the conclusion.** On upload and echo, eight
Tokio workers used less CPU than 32 Unslow workers in 64/64 pairs and
served more requests per second in 62/64. This comparison used the same
trials and the same available CPUs.

## Serve the same data

The [scheduled experiment](../../BULK.md) used one
[Xeon Platinum 8488C guest](machine.txt) with 16 cores and two threads
per core. The server could run on all 32 logical CPUs. The client
shared 12 of them. All 384 launches ran over HTTP/1.1 on loopback.
Each launched a fresh server and sent 131,072 timed requests on 128
persistent connections. Every body was 64 KiB in the tested direction.

* Upload reads and verifies all 8 GiB on the server and replies `ok`.
* Download sends 8 GiB from a prebuilt in-memory buffer.
* Echo streams 8 GiB from incoming body to outgoing body.

Both generators used the same [server executable](../../../src/application.rs).
The checked Hyper client ran on stock Tokio and verified sequences and
payloads after warming each connection. Released oha 1.5.0 included
connection establishment and checked status and aggregate bytes. Only
compare runtimes within each client. See also [changing the client
runtime](../intel-clients/README.md), a different experiment.

## Against the same worker count

Each cell gives the change from Tokio to Unslow in randomized seeds
261227339 and 261227340. Each seed used eight complete blocks. Values
compare medians of eight processes per arm. CPU includes client and
server user and system time per successful request. Tails are medians
of process percentiles. A passing pair saves at least 5% CPU, increases
throughput at least 5% and keeps p99 and p99.9 within +5% and +10%.

| Client | Workload | Workers | CPU | Replies/s | p99 | p99.9 | Passing pairs |
|---|---|---:|---:|---:|---:|---:|---:|
| Hyper | Upload | 32 | −11.4 / −11.9% | +39.1 / +39.8% | −43.5 / −46.5% | −49.2 / −47.8% | 16/16 |
| Hyper | Echo | 32 | −6.5 / −6.7% | +19.7 / +23.3% | −42.3 / −46.0% | −34.6 / −38.2% | 15/16 |
| Hyper | Download | 32 | +15.1 / +12.7% | +13.6 / +15.2% | −13.7 / −11.9% | −6.4 / +7.8% | 0/16 |
| oha | Upload | 32 | −8.9 / −9.5% | +53.8 / +59.8% | −55.3 / −54.0% | −29.9 / −16.7% | 13/16 |
| oha | Echo | 32 | −6.1 / −5.9% | +41.8 / +40.4% | −47.0 / −48.3% | −26.8 / −8.1% | 10/16 |
| oha | Download | 32 | +15.5 / +16.7% | +13.0 / +10.3% | +2.7 / +2.0% | −61.5 / −52.4% | 0/16 |
| Hyper | Upload | 8 | −6.7 / −6.3% | −14.3 / −10.5% | −6.7 / −11.4% | −31.3 / −40.5% | 1/16 |
| Hyper | Echo | 8 | +1.7 / −0.1% | −6.9 / −3.6% | −0.6 / −3.2% | +0.1 / −9.3% | 0/16 |
| Hyper | Download | 8 | +2.2 / +2.8% | +13.4 / +16.7% | −13.9 / −14.4% | −16.0 / +0.5% | 0/16 |
| oha | Upload | 8 | −5.9 / −6.3% | −2.9 / +0.1% | +0.3 / −13.2% | +132.4 / +45.8% | 0/16 |
| oha | Echo | 8 | −1.6 / −0.9% | −1.5 / −0.6% | +0.6 / −0.7% | +94.5 / +116.6% | 0/16 |
| oha | Download | 8 | +2.8 / +0.1% | +9.2 / +7.0% | −0.7 / +1.8% | −20.9 / −65.1% | 0/16 |

All four 32-worker upload and echo comparisons cleared the limits on
both sets of medians. Recomputing after omitting one complete block
at a time preserved those passes in 60/64 checks. All four exceptions
were oha echo. Hyper upload and echo had also passed in the
[shorter three-machine study](../../REPLICATION.md). This longer
experiment tested Intel only.

## Where the time went

At 32 workers with oha, uploads rose from 176k / 172k to 270k / 275k
replies/s. Combined CPU fell from 61.0 / 61.3 to 55.6 / 55.5 µs.
Median server system time fell by 8.4 / 8.7 µs per reply, enough to
cover higher server user time and client CPU. Median server context
switches rose from 185 / 182 to 770 / 743 per thousand replies.

For downloads with the same client, combined CPU rose from 46.1 /
46.7 to 53.3 / 54.5 µs. Median server system time rose from 14.5 /
14.7 to 19.8 / 20.0 µs and server user time from 3.1 / 3.1 to
4.9 / 5.3 µs. Server switches also increased, from 49 / 46 to
641 / 694 per thousand replies. Neither the switch count nor the
time breakdown identifies a causal mechanism.

These directions hold beyond the medians. In all 96 pairs at 32 workers
the Unslow server switched more often. In all 64 upload and echo pairs
it spent less system time per reply. In all 32 download pairs it spent
more. For uploads the saving in server system time alone exceeded the
combined CPU saving in every pair. Client CPU rose in all 32. See
[the accounting checks](../../../test_explore.py) and
[individual blocks](../../../EXPLORER.md).

At eight workers, Tokio uploads already reached 294k / 287k with
49.8 / 49.8 µs combined CPU. Using eight Unslow workers brought the
cost to 46.9 / 46.7 µs, but raised p99.9 from 3.8 / 4.7 to 8.8 / 6.9 ms.
This agrees with the [separate four-width trial](../intel-transfers/README.md)
on the risk of choosing the default pool width as the only baseline.

## Connection and replay checks

[Listener counters](bulk-sockets.csv) recorded exactly 128 accepts
in every launch. Every one of the 49,152 sockets served multiple
requests. Each Hyper socket served eight warmups and 1,024 timed
calls. With oha the per-socket range was 784–1,280 on upload,
840–1,230 on echo and 867–1,327 on download.

Both [first](bulk-261227339.jsonl.gz) and [second](bulk-261227340.jsonl.gz)
archives include all launches. They total 50,331,648 timed responses,
196,608 warmups and two machine-wide guest steal ticks. The collector
was frozen at [b227f94](https://github.com/pwrdrvr/unslow/commit/b227f94).
Use the current reporting checkout and run
`python3 -B -m wide.bulk wide/results/intel-bulk --check` from
`experiments/http`. The replay checks [medians](bulk-medians.csv.gz),
[pair changes](bulk-pairs.csv.gz), [limits and omissions](bulk-screen.csv.gz),
[order sensitivity](bulk-orders.csv.gz) and the connection table.
