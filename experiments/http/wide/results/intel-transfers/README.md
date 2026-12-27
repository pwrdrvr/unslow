# Long HTTP transfers on 32 Intel vCPUs

**At 32 workers, Unslow moved more data per second with less total
CPU. The fastest Tokio upload server used eight workers.** It handled
295–297 thousand replies/s, ahead of either Unslow pool chosen on the
other seed. At 25,000 uploads/s the 32-worker Unslow service used
more CPU than Tokio.

The [same release oha client](../../TRANSFERS.md) drove both servers.
Each unpaced process sent 131,072 requests carrying 64 KiB each
(8 GiB of body data in total). The upload response was two bytes,
while echo streamed the data back. The server had access to all 32
vCPUs on [16 cores](machine.txt), including the client's 12. These
are loopback measurements of two competing processes. This experiment
changes the server. The [client experiment](../intel-clients/README.md)
changes oha itself.

## What happens at a given worker count

Each entry compares Unslow to Tokio within a seed, using the ratio of
the two process medians. The first number uses seed 261227335 and the
second 261227336. Combined CPU is user plus system time for client
and server per successful reply. Each tail is the median of process
percentiles. The last column counts individual pairs meeting all four
[limits](../../../screen.py) across both seeds.

| Workload | Workers | CPU | Rate | p99 | p99.9 | Pairs |
|---|---:|---:|---:|---:|---:|---:|
| Upload | 4 | +1.6 / +1.4% | +18.8 / +18.0% | −37.6 / −39.8% | +218 / +315% | 0/16 |
| Upload | 8 | −6.9 / −6.1% | −2.5 / −1.8% | −11.8 / −11.2% | +92 / +31% | 2/16 |
| Upload | 16 | −14.5 / −14.2% | +17.3 / +24.9% | −48.7 / −56.8% | −19.8 / −10.5% | 12/16 |
| Upload | 32 | −11.1 / −11.1% | +54.2 / +55.7% | −52.2 / −52.8% | −29.7 / −26.4% | 15/16 |
| Echo | 4 | +3.6 / +3.2% | +7.5 / +10.8% | −16.2 / −29.4% | +78 / +150% | 0/16 |
| Echo | 8 | −0.7 / −1.5% | +0.8 / −2.3% | −1.3 / +4.0% | +121 / +72% | 0/16 |
| Echo | 16 | −8.0 / −8.3% | +6.4 / +6.6% | −36.4 / −34.7% | +30.4 / +1.1% | 7/16 |
| Echo | 32 | −7.4 / −7.9% | +42.2 / +41.3% | −49.0 / −49.5% | −34.8 / −7.9% | 13/16 |

In all 16 matched launches of each saturated 32-worker comparison
Unslow saved CPU, increased rate and lowered p99 together. The
fourth limit allowed a 10% increase in p99.9. Omitting any one
block preserved both 32-worker median wins and the 16-worker upload
win in each seed. All launches are included, with four guest steal
ticks recorded across the experiment.

In the 32-worker uploads, median server system time per reply fell
from 27.6 / 27.5 to 18.6 / 18.9 µs. User time rose from 7.7 / 7.9 to
8.1 / 8.1 µs and the client also spent more CPU. Server switches per
1,000 replies rose from 183 / 189 to 688 / 708. A switch count alone
does not explain the CPU result.

## Selecting the pool before comparing

Choose the highest median rate per runtime using all four widths on
one seed, then compare the chosen widths on the other seed. Repeat
with the roles reversed. These reuse the same measurements.

| Test seed | Tokio / Unslow workers | Replies/s in thousands | CPU | Rate | p99 | p99.9 |
|---|---|---:|---:|---:|---:|---:|
| Upload 335 | 8 / 4 | 297 / 289 | −7.4% | −2.8% | −43.1% | +144% |
| Upload 336 | 8 / 8 | 295 / 290 | −6.1% | −1.8% | −11.2% | +31% |
| Echo 335 | 8 / 8 | 252 / 254 | −0.7% | +0.8% | −1.3% | +121% |
| Echo 336 | 8 / 8 | 257 / 251 | −1.5% | −2.3% | +4.0% | +72% |

At fixed demand the release client instead offered 25,000 uploads/s
with corrected latency. At 32 workers median combined CPU rose from
73.5 / 73.5 to 90.3 / 93.8 µs per reply. Median p99 fell from
5.53 / 6.46 to 1.75 / 2.99 ms. With eight workers CPU stayed
closer, 69.7 / 69.2 vs 67.0 / 70.0 µs. Rate was capped by design.

## Connection and replay checks

Every one of the 384 launches opened 128 connections. Across 37,748,736
responses, all 49,152 accepted sockets handled multiple requests.
The per-socket ranges were 629–1,888 uploads, 525–2,151 echoes and
214–319 paced uploads. See [the socket counters](transfer-sockets.csv).

The server and harness were frozen at [f94fd2e](https://github.com/pwrdrvr/unslow/commit/f94fd2eb1210f30359590a90068782161341d2c9).
From `experiments/http` run
`python3 -B -m wide.transfers wide/results/intel-transfers --check`.
This validates both compressed JSONL files and reproduces the
medians, paired changes, order checks, limits and held-out choices.
The console grid reports median changes within each pair, which can
differ from the ratios of medians used above.
