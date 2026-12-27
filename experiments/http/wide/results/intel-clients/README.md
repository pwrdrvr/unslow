# Running oha itself on 32 Intel vCPUs

**Unslow finished sooner and used more CPU** for the 64 KiB transfers.
This happened in **96 of 96** comparisons of upload, download and echo
including time to start and stop oha. It also happened when using oha's
own request clock. Choose stock Tokio here if the goal is to reduce
CPU per useful job. The faster load generator is interesting if the
goal is to apply more load with the same CPU mask and there are idle
cores to spend.

These trials change the **client** runtime. The server and the price
service ran stock Tokio throughout. The [server experiment](../intel/README.md)
uses a separate stock oha executable to change only the server.

## The same Rust application

We [built oha 1.5.0](../../../oha/README.md) with a manifest substitution.
All original Rust files, including `#[tokio::main]`, match in the two
default builds. A second pair gives the same entry attribute an explicit
32-worker count. An [identity program](identity.json) built with the same
dependencies and entry attribute verified the handle and a child task.
The client's direct spawn calls use the selected runtime. Dependencies
that use stock Tokio directly still use it.

| Build | Tokio | Unslow |
|---|---|---|
| Default | T, 32 workers | U, 32 owners and 96 reserve workers |
| Explicit | T32, 32 workers | U32, 32 owners and no reserve workers |

The [Intel guest](machine.txt) had 16 cores with two threads apiece.
The client could use all 32 logical CPUs. The server used 16 of the
same CPUs and pricing used four. These are loopback tests with
competing processes. Adding reserves changed the number of threads,
not the CPU allowance. Two randomized, position-balanced seeds
produced 16 blocks per route. We retained every launch. The machine
reported zero steal ticks during all 384 timed trials.

## Default entry attribute

Each cell shows the median of paired changes for seed 261227327 and
then 261227328, eight pairs each. Higher rate is better. Total CPU
includes oha, the server and any pricing process per successful reply.
The rate in this table uses oha's request clock.

| Route | Client CPU | Total CPU | Rate | p99 | p99.9 |
|---|---:|---:|---:|---:|---:|
| Echo 64 KiB | +20.0 / +21.4% | +8.6 / +9.3% | +46.8 / +48.3% | −32.9 / −30.5% | −19.0 / +12.4% |
| Upload 64 KiB | +38.4 / +38.0% | +14.1 / +13.7% | +51.0 / +54.5% | −33.0 / −33.4% | −22.9 / −9.8% |
| Download 64 KiB | +38.2 / +41.2% | +28.7 / +32.0% | +70.6 / +67.8% | −9.6 / −1.8% | −22.2 / +4.1% |
| Echo 1 MiB | +6.7 / +11.6% | +3.6 / +5.9% | +0.2 / −2.6% | −2.6 / +7.0% | +0.0 / +9.1% |
| Inline basket | +101.5 / +97.5% | +34.3 / +33.9% | +41.6 / +37.8% | +8.9 / +8.6% | −28.6 / +8.1% |
| Eight children | +69.6 / +76.7% | +14.9 / +13.8% | +12.6 / +17.3% | −12.4 / −14.0% | −8.9 / −15.6% |

## Explicit 32 workers on each side

| Route | Client CPU | Total CPU | Rate | p99 | p99.9 |
|---|---:|---:|---:|---:|---:|
| Echo 64 KiB | +19.8 / +18.0% | +8.5 / +7.3% | +32.9 / +33.6% | −27.3 / −22.7% | −20.0 / −2.0% |
| Upload 64 KiB | +32.2 / +32.0% | +12.9 / +10.9% | +38.8 / +24.8% | −20.8 / −13.2% | −34.7 / −24.4% |
| Download 64 KiB | +39.0 / +35.5% | +29.5 / +27.5% | +42.8 / +47.7% | +26.8 / +15.6% | −9.0 / −9.8% |
| Echo 1 MiB | +5.4 / +4.9% | +3.3 / +4.0% | −3.0 / −1.1% | +9.6 / −3.0% | +15.1 / +5.5% |
| Inline basket | +85.1 / +86.0% | +32.0 / +31.6% | +34.8 / +29.5% | +21.9 / +25.2% | −19.2 / −11.5% |
| Eight children | +80.1 / +65.4% | +15.3 / +12.6% | +20.1 / +6.8% | −4.0 / −10.9% | −31.4 / −14.4% |

Across both tables 191 of 192 pairs used more total CPU. None passed
[all four limits](actual-screen.csv.gz). At 1 MiB the default build
lost 10.8% and 14.4% in requests per second measured over the full
process lifetime.

## Where the time went

oha starts its request clock after name resolution and stops it
before awaiting the collector's final result and printing statistics.
The harness also measures an outer interval around the entire client
subprocess and takes child-process user and system CPU differences.
On 64 KiB echo with default settings, the full-process rate increased
36.4% and 37.3%, less than the 47–48% on oha's clock. For explicit
32-worker clients the full-process rate increased 30.7% and 31.5%.

Medians across the 16 individual default echo launches per client
illustrate the cost of achieving that rate.

| Quantity | Stock | Unslow |
|---|---:|---:|
| Requests/s on oha's clock | 191,339 | 287,655 |
| Requests/s over process lifetime | 179,446 | 249,521 |
| Average CPU cores used by oha | 6.88 | 11.60 |
| Client user CPU per request | 10.33 µs | 12.86 µs |
| Client system CPU per request | 27.92 µs | 33.34 µs |
| Client context switches per request | 0.109 | 0.993 |
| Time outside oha's request clock | 11.32 ms | 17.30 ms |

The extra user and kernel time are measured. These counters alone
cannot assign that difference to a particular wake, thread or syscall.
Even the two stock binaries, with the same worker count, had noticeable
tail variation. For example their paired median echo p99.9 difference
was −0.7% in one order and +25.8% in the other.

## Keep-alive and work verification

We checked 10,551,296 HTTP responses, all status 200, no reported
errors and the expected total response bytes. oha does not compare
each byte with an oracle. Every launch accepted **exactly** 128 HTTP/1.1
sockets for 32,768 requests or 32 sockets for 1,024 large requests.
All 43,008 accepted sockets were reused, each for 23–571 calls.
All 16,384 price connections matched their HTTP peer's call count.

A [separate short check](../intel-proxy/oha-lanes.csv) showed that
requesting 128 lanes can leave some unused with only 512 requests.
Our [full-block preflight](actual-preflight.ndjson.gz) verified 659,456
replies across 24 launches before timing. The preflight is excluded
from every comparison and every timing total.

[Socket checks](followup-sockets.csv) · [Paired metrics](actual-pairs.csv.gz)
· [Order sensitivity](actual-orders.csv.gz) · [First seed](actual-261227327.jsonl.gz)
· [Second seed](actual-261227328.jsonl.gz) · [Reproduction](../../FOLLOWUP.md)
