# Which load did we hold fixed?

The historical four-limit screen asks for simultaneous improvement in
rate and combined CPU per reply, with limits on two latency regressions.
It is useful for identifying an easy switch. It misses throughput gains
that cost more CPU. It also cannot identify sustained capacity. This
second reading preserves the original data, pairings and verdicts.

## All of these clients ran on the server guest

The [verifier](verify.py) audits the saved affinity masks of the load
generator and HTTP listener, or the proxy for Pingora. All 10,896
launches used loopback. None measured a separately hosted client.

| Guest size | Overlapping logical CPUs | Disjoint logical CPUs | Total |
|---|---:|---:|---:|
| 8 vCPUs | 0 | 2,672 | 2,672 |
| 32 vCPUs | 5,984 | 2,240 | 8,224 |

All 2,240 disjoint cases on the larger guests also used separate
physical cores according to the guest topology. The smaller records
only establish separate logical CPU numbers. Overlap permits direct
competition for execution time. It does not count how often the
client displaced a server thread. Disjoint masks prevent that direct
competition but leave a shared kernel, memory system and loopback path.
Moving to a real network introduces NIC, bandwidth and RTT limits.
Neither CPU accounting nor subtracting client CPU removes those effects.

Use these runs to study local mechanisms. A claim about a server
under network load needs a new off-host experiment. Record the distinct
machine identities, CPU sets, socket counts on each leg, bytes and
driver headroom. Start with the small basket. Even 25,000 uploads/s
at 64 KiB would require 13.1 Gbit/s of payload in one direction alone.
Use enough separate load generators and verify the server link also
has headroom. For a proxy, move the origin off the proxy guest too.

## The basket server at three loads

The [application](wide/SERVICE.md) parses a basket, looks up prices in
a separate in-memory process over TCP, then spawns and joins eight
tasks and serializes the response. The load generator is released
oha 1.5.0. All 128 HTTP connections and 128 price sockets persisted.
The two servers used **16 workers each** on the same 16 logical CPUs.
The client had 12 other logical CPUs and prices had four. These 32 vCPUs
were 16 physical Intel cores with SMT. The
[pool builder](https://github.com/pwrdrvr/unslow/blob/09947706ae83c5ac2abce1e4ee9b9361e810a680/experiments/http/src/application.rs#L71-L91)
sets only `worker_threads(16)` for this arm. Unslow therefore had
**no reserve workers**. This comparison cannot test the benefit of
[admitting a spare](../dispatch/README.md).

Each cell gives the percentage change from stock Tokio to Unslow,
using ratios of medians in two randomized orders of eight pairs each.
CPU is combined user and system time across all three processes per
completed reply. Percentiles are medians of per-process percentiles.

| Offered requests/s | Observed rate | CPU/reply | p50 | p99 | p99.9 |
|---|---|---|---|---|---|
| 50,000 | Both ≈49.8k/s | +18.7 / +20.3% | −5.7 / −5.2% | −20.4 / −16.1% | +20.6 / +7.7% |
| 125,000 | Both ≈124.2k/s | −8.5 / −7.7% | −32.3 / −36.9% | +36.4 / +28.4% | +1.8 / +51.3% |
| Uncapped | +112.5 / +96.8% | −15.2 / −13.7% | −57.5 / −55.4% | −48.5 / −45.4% | +215.2 / +49.5% |

At 125k, CPU and p50 fell in all 16 pairs. Median p99 went from
10.54 / 11.59 ms to 14.38 / 14.88 ms. Within pairs, p99 rose in
**8/16**, p99.9 in **13/16**. The server switched contexts more
often per request in all 16. Fewer switches cannot explain this example.
The request windows lasted about half a second. Repeat before treating
the median p99 changes as a reliable regression estimate. The archive
has no p95 for these trials. Interpolating it from other percentiles
would invent a measurement.

With no rate cap, the same application served about twice as many
replies per second for a short interval. The old screen passed only
3/16 pairs. Both statements can be true. A change in uncapped latency
describes what happened at **different achieved rates**. It cannot
predict the latency change at 125k/s. Also check the [inline control](wide/results/intel-service/README.md).
At 125k/s simply computing the items inline saved CPU on both runtimes.

## Re-reading all 32-vCPU HTTP launches at 3a7e332

[Replay](demand.py) uses the same 257 disjoint comparisons and 8,224
timed launches as the [explorer](EXPLORER.md). Each setting has two
randomized orders on one guest. The settings include different machines,
endpoints, clients, payloads, placements and worker counts. They do
not estimate how often an arbitrary application will benefit.

| Question | Observation |
|---|---|
| At fixed concurrency, did uncapped rate increase by at least 5% in both orders? | 101/235 settings. In 75 of these Unslow was faster in every pair. In 32/235, rate fell at least 5% in both orders. |
| Did CPU per reply and rate **both rise** at least 5% in both orders? | 22/235. Nine changed the server and 13 changed the client. |
| At the same target rate, did both achieve at least 98% of target? | 352/352 pairs across 22 settings. This is an average delivery check. |
| At the same target rate, did combined CPU/reply change by at least 5% in both orders? | Lower in 5/22, higher in 9/22. Two of the five savings accompanied a p99 increase of at least 5% in both orders. |
| Do these runs establish sustained capacity? | No. 7,405/7,520 uncapped request windows were under one second. The median was 146 ms and the longest 1.60 s. No plateau, steady queue depth or limiting resource was established. |

For a single launch with N successes, duration W and CPU time C,
`(N / W) × (C / N) = C / W`. At a fixed rate a lower CPU cost per
success lowers CPU consumption per second. At different rates a faster
system can use more CPU per success by using more CPU per second.
When both systems are pinned at the same actual CPU consumption
per second, a higher rate requires lower CPU per success.

For example, [Intel 64 KiB downloads](wide/results/intel-bulk/README.md)
with oha and 32 server workers improved from 239k to 270k replies/s
in the first order. CPU rose from 46.1 to 53.3 µs/reply. The median
of C/W rose from 10.88 to 14.48 CPU-seconds per request-window second.
These numbers include generator costs and some CPU measured outside
the request window. They are **not** server utilization. Compute the
ratio inside each launch before aggregating. Separate medians need
not multiply exactly.

### A limitation of the offered-rate tests

All 704 paced launches use oha. With the pinned fixed-count
[rate option](https://github.com/hatoo/oha/blob/v1.5.0/src/main.rs#L672-L686),
the producer waits for a deadline, then timestamps the
[actual enqueue](https://github.com/hatoo/oha/blob/v1.5.0/src/client.rs#L1248-L1259).
The [HTTP/1 path](https://github.com/hatoo/oha/blob/v1.5.0/src/client.rs#L1356-L1374)
uses that stamp for [corrected duration](https://github.com/hatoo/oha/blob/v1.5.0/src/client.rs#L55-L58).
That counts the wait for a free client connection. It misses producer
lateness **before** that stamp. At 125k/s the scheduled gap is 8 µs.
We did not record actual release spacing or per-request deadlines,
so we cannot recover due-to-reply percentiles or attribute a tail to
a particular scheduler or to the generator.

### Replay locally

From the repository root with Python 3.11 or newer, run

```sh
python3 -B experiments/http/verify.py
python3 -B experiments/http/demand.py
python3 -B experiments/http/demand.py --csv > demand.csv
```

The 514 rows separate order seeds. `t_` and `u_` identify Tokio
and Unslow. Ratios are Unslow divided by Tokio. Each `_higher_in`
counts strict increases among eight pairs. `cpu_per_elapsed` divides
the CPU recorded for the launch by the client's request window.
The 5% cut is descriptive. There is no independence assumption
across settings or test of statistical significance.

## Next experiment

1. **Equal offered load.** Submit the same open-loop trace in both
   arms on a separate, calibrated generator. Preserve request mix, sizes,
   identities, scheduled times, connection counts and reuse. Repeat even,
   jittered and bursty traces at identical mean rates. Use absolute RPS
   shared by the two builds. A fraction of each build's own peak would
   change demand. Record intended start, producer release, socket send,
   server admission, enqueue, poll start, handler end and verified reply.
   Use local monotonic differences on each machine. Cross-machine clock
   subtraction requires a measured synchronization error bound.
2. **Throughput ceiling.** Increase concurrency and offered rate in
   separate sweeps. Keep a fixed CPU set, quotas and peer placement.
   Use warmed, constant-duration windows. Plot validated successes in
   the window per second, offered vs accepted vs completed, failures,
   per-route mix, queue growth and drain. Report a throughput plateau
   and its limiting resource even if latency deteriorates. Saturated
   CPU can mean spinning. A service can plateau below 100% CPU because
   of a lock, connection cap, network, generator or downstream limit.
   Increase generator headroom separately to test that explanation.
3. **Usable capacity.** Report the highest sustainable offered rate
   meeting agreed error, backlog and latency budgets alongside raw peak
   throughput. Charge dropped, timed-out and missing arrivals against
   the offered cohort. Show in-window completions and late drain
   separately. Never give an efficiency win to a build that quietly
   loses more expensive requests.
4. **Repetition.** Pilot for the knee, then freeze a common set of
   rates including low demand, just below and above that knee. Start
   with 30 s warmup and 60 s measured windows, lengthen to collect
   at least a million scheduled arrivals per latency window when
   comparing p99.9. These are proposed starting values. Balance and
   randomize build order, retain the seed and repeat on fresh guests.
   Report paired uncertainty by independent window or host. Keep CPU
   by endpoint, system/user time, pressure, throttling, switches, work
   completed and p50/p95/p99/p99.9 separate.

For open-loop generation, [k6 arrival-rate executors](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/open-vs-closed/)
can decouple issuance from completion. Count
[dropped iterations](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/dropped-iterations/)
and verify server work independently. A constant average rate or a
successful load-generator exit is insufficient evidence of a matched trace.
