# Long transfers on 32 Graviton3 cores

**The upload advantage survived tuning both pools for throughput.**
With 32 Unslow workers versus 16 Tokio workers, all 16 pairs used less
combined CPU and served more requests per second. Across the two order
seeds, CPU fell 16% and throughput rose 6.5–7%. The cost was p99.9,
up 68–88%. Only one pair met all four limits.

Holding both pools at 32 workers instead produced a much larger
advantage. Upload used **39% less CPU per reply** and delivered
**74% more replies/s**, with lower p99 and p99.9 at both medians.
For Pingora, even perfect upstream reuse left a large loss at 20 clients.

The [fixed plan](../../TRANSFERS.md) used released oha 1.5.0 with
128 HTTP/1.1 keep-alive connections. Each uncapped launch sent 131,072 POSTs
of 64 KiB, or 8 GiB in total. Upload checks the body and returns
two bytes. Echo streams the same 8 GiB back. The server had access to
all 32 vCPUs on a [c7g.8xlarge](machine.txt) with one thread per core.
The load generator shared 12 of them. The experiment used loopback
and excluded TLS. A separate paced upload used 32,768 requests.

## Fixed worker count

Each cell compares Unslow with Tokio in order seeds 261227335 and
261227336. Each uses a ratio of medians across eight processes per
runtime. CPU includes user and system time of all measured processes
per reply. Tails are medians of individual process percentiles.
**Three** counts pairs with lower CPU, higher throughput and lower p99
together. **Four** counts pairs saving at least 5% CPU, increasing rate
at least 5%, with p99 and p99.9 up by at most 5% and 10% respectively.
Neither count implies the other.

| Route and workers | CPU | Replies/s | p99 | p99.9 | Three | Four |
|---|---:|---:|---:|---:|---:|---:|
| Upload 4 | −0.2 / −1.2% | +27.6 / +28.7% | −44.3 / −54.2% | +177.2 / +120.3% | 12/16 | 0/16 |
| Upload 8 | −8.7 / −8.3% | +19.0 / +16.7% | −22.7 / −20.7% | +342.7 / +488.3% | 16/16 | 0/16 |
| Upload 16 | −16.5 / −16.5% | +5.2 / +4.1% | +0.9 / +0.5% | +63.1 / +171.8% | 7/16 | 0/16 |
| Upload 32 | −38.7 / −38.6% | +73.7 / +73.8% | −67.0 / −66.7% | −16.2 / −29.9% | 16/16 | 15/16 |
| Echo 4 | +2.4 / +2.8% | +19.2 / +18.2% | −31.4 / −38.5% | +111.7 / +119.8% | 0/16 | 0/16 |
| Echo 8 | −0.9 / −0.8% | +5.1 / +5.8% | +0.3 / −0.1% | +81.0 / +254.3% | 9/16 | 0/16 |
| Echo 16 | −12.2 / −11.5% | −1.4 / −2.3% | +6.3 / +7.0% | +76.0 / +109.9% | 0/16 | 0/16 |
| Echo 32 | −26.5 / −27.7% | +36.8 / +39.5% | −54.3 / −55.0% | −42.8 / −35.3% | 16/16 | 16/16 |

## Accounting at 32 workers

Each entry lists both seeds for Tokio followed by both for Unslow.
The CPU figures are µs per reply. Server switches are per 1,000
replies. Separate medians need not sum to the total.

| Metric | Upload | Echo |
|---|---:|---:|
| Thousands of replies/s | 225.2 / 223.1 → 391.0 / 387.8 | 202.5 / 203.4 → 276.9 / 283.9 |
| Combined CPU | 75.02 / 75.25 → 46.02 / 46.24 | 88.60 / 89.37 → 65.08 / 64.65 |
| Server user time | 10.06 / 10.24 → 7.36 / 7.52 | 7.15 / 7.01 → 5.06 / 5.03 |
| Server system time | 39.39 / 39.81 → 14.32 / 13.77 | 44.01 / 44.87 → 21.99 / 22.06 |
| Client CPU | 25.17 / 25.39 → 24.31 / 24.85 | 37.22 / 37.38 → 38.29 / 37.62 |
| Server switches | 349 / 339 → 442 / 398 | 318 / 317 → 491 / 502 |
| p99 in ms | 1.97 / 1.96 → 0.65 / 0.65 | 1.96 / 1.94 → 0.89 / 0.87 |
| p99.9 in ms | 3.17 / 3.18 → 2.66 / 2.23 | 3.66 / 3.69 → 2.09 / 2.39 |

The saving in server system time was about 25–26 µs per upload and
22–23 µs per echo. Both user and system time on the server fell in
every 32-worker pair, while server context switches per reply increased
in every pair. A switch count cannot tell us which kernel operations
cost time.

## Choosing by throughput on the other seed

Choose the fastest of four widths independently on each runtime.
Measure the [selected pair](transfer-choices.csv.gz) on the other
order and reverse the roles. The same guest ran both sets.

| Route and test seed | Workers, Tokio / Unslow | Thousands of replies/s | CPU | Rate | p99 | p99.9 | Passes |
|---|---:|---:|---:|---:|---:|---:|---:|
| Echo 335 | 16 / 32 | 289.7 / 276.9 | −10.6% | −4.4% | +8.6% | +13.4% | 0/8 |
| Echo 336 | 16 / 16 | 290.6 / 283.8 | −11.5% | −2.3% | +7.0% | +109.9% | 0/8 |
| Upload 335 | 16 / 32 | 365.4 / 391.0 | −16.5% | +7.0% | +2.5% | +87.9% | 0/8 |
| Upload 336 | 16 / 32 | 364.0 / 387.8 | −16.1% | +6.5% | +0.9% | +67.9% | 1/8 |

For uploads the fastest stock pool also gave the best p99.9 among its
four widths. With that pool as the baseline, median p99.9 rose from
1.41 / 1.33 ms to 2.66 / 2.23 ms. In 15/16 pairs it was higher with
Unslow. Median p99 changed by just 1–3%. Median CPU fell from
55.1 / 55.1 to 46.0 / 46.2 µs per reply. Even against the lowest
stock CPU cost, at eight workers, the 32-worker Unslow server used
8.3–9.0% less CPU and served more requests per second.

Echo made a different trade. All 16 selected pairs saved CPU,
but throughput rose in just one. On [Intel](../intel-transfers/README.md)
the fastest Tokio pool used eight workers for both routes. Each guest
ran the same plan. The numerical changes cannot isolate the effect
of the instruction set from the rest of the platform.

## Uploads at 25,000/s

The paced runs used latency correction. Throughput was capped.
The table uses the same order and units as the accounting section.

| Workers | Combined CPU | p99 in ms | p99.9 in ms |
|---:|---:|---:|---:|
| 4 | 97.53 / 99.67 → 98.55 / 93.65 | 2.47 / 2.02 → 3.03 / 3.33 | 19.64 / 17.62 → 14.56 / 16.41 |
| 8 | 96.33 / 97.53 → 97.64 / 96.90 | 2.04 / 1.87 → 1.71 / 2.07 | 15.58 / 12.17 → 18.08 / 15.38 |
| 16 | 108.82 / 108.47 → 92.06 / 94.08 | 1.57 / 1.17 → 1.44 / 1.96 | 14.45 / 13.99 → 15.13 / 15.77 |
| 32 | 112.24 / 111.22 → 95.35 / 94.93 | 1.60 / 1.92 → 1.74 / 2.42 | 12.70 / 18.61 → 13.67 / 18.77 |

At this demand all 16 pairs at 32 workers saved CPU on Graviton3.
Median p99 rose in both orders. On Intel the 32-worker paced server
used more CPU on Unslow. Fixed demand and saturated tests answer
different questions.

Every direct launch had exactly 128 accepts. The [listener accounting](transfer-sockets.csv)
covers all 49,152 sockets and 37,748,736 replies. Per-socket counts
ranged from 482–2,172 for upload, 462–2,197 for echo and
198–306 for paced upload. No guest steal ticks were recorded during
any of the 384 direct or 128 proxy trials.

## Pingora upstream reuse

The separate [proxy check](../../FOLLOWUP.md) used 32 workers on
the same host, two new randomized seeds (261227331 and 261227332),
40,960 requests per launch and a 256-byte origin response. The client
kept its connections open. The proxy used a shared upstream pool key
or a distinct key per client. Columns use the fixed-worker definitions.

| Clients and key | CPU | Replies/s | p99 | p99.9 | Three | Four |
|---|---:|---:|---:|---:|---:|---:|
| 20 shared | −10.9 / −10.7% | −75.2 / −74.9% | +354.7 / +351.0% | +284.7 / +303.7% | 0/16 | 0/16 |
| 20 per-client | −13.2 / −11.2% | −74.5 / −75.4% | +244.6 / +256.5% | +205.5 / +221.0% | 0/16 | 0/16 |
| 128 shared | +1.1 / +1.2% | −18.8 / −18.3% | +18.6 / +17.2% | +34.2 / +55.4% | 0/16 | 0/16 |
| 128 per-client | −13.8 / −13.3% | −13.9 / −13.2% | +15.6 / +10.1% | +24.3 / +6.0% | 0/16 | 0/16 |

[Origin connection counts](upstream-counts.csv) below sum opens
after warmup in all 16 trials per runtime. For the per-client condition
the last column counts [pairs](upstream-persistent.csv.gz) with exactly
one origin connection per client throughout both processes, with every
connection serving the expected number of requests.

| Clients | Shared, Tokio / Unslow | Per client, Tokio / Unslow | Both persistent |
|---:|---:|---:|---:|
| 20 | 0 / 64 | 0 / 0 | 16/16 |
| 128 | 198 / 10,689 | 0 / 0 | 15/16 |

At 20 clients, each per-client trial used exactly 20 connections
on each leg. Even then throughput dropped from 176k / 175k to
45k / 43k replies/s. Reopening upstream sockets cannot explain
that loss.

At 128 clients under Unslow, the shared policy opened 10,689 origin
sockets during measurement. The per-client policy opened zero after
warmup. One Unslow process opened an additional socket **during
warmup**, accounting for the one exception to the strict check above.
All 16 per-client comparisons still had lower throughput on Unslow.
In the [Intel proxy study](../intel-proxy/README.md) the same policy
gave gains at 128 clients. A choice of upstream keys can affect both
connection reuse and the comparison itself.

## Replay

The application and harness used [f94fd2e](https://github.com/pwrdrvr/unslow/commit/f94fd2eb1210f30359590a90068782161341d2c9).
From `experiments/http` run

```sh
d=wide/results/arm-transfers
python3 -B -m wide.transfers "$d" --check
python3 -B -m wide.upstream "$d" --check
python3 -B -m wide.proxy_width "$d" --check --initial
python3 -B -m wide.audit "$d" --check --followup upstream
```
