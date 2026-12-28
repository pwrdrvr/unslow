# HTTP through an application, a load generator and a reverse proxy

**Same-host archive.** All 10,896 trials used loopback, including
4,912 with separate client and listener CPU masks. In the remaining
5,984 the CPU masks overlapped. See the [placement audit](DEMAND.md#all-of-these-clients-ran-on-the-server-guest).
Use a separate load generator host for new service comparisons.

**[Read the results by load](DEMAND.md).** The uncapped runs measure
observed rate at fixed concurrency. They do not establish sustained
capacity. For CPU and latency at a shared target rate use the paced
comparisons and check the timestamp limitations before interpreting tails.

**[Download the offline explorer](https://github.com/pwrdrvr/unslow/raw/refs/heads/main/experiments/http/wide/results/unslow-http.zip)**
and open `unslow-http.html` after unzipping. [Preview and usage](EXPLORER.md)
cover 257 configurations on the 32-vCPU guests. For the effect
of choosing a reference, see [all measured alternatives](wide/ALTERNATIVES.md).

The eight- and 32-vCPU studies together include 10,896 timed HTTP
launches and 401,758,208 measured replies. Direct servers accepted
exactly the requested socket count on every launch, 893,184
connections in total. The builds with per-connection counts confirmed
reuse on all 280,576 sockets they recorded. Pingora's separate
upstream pool sometimes opened more origin sockets. The proxy reports
account for those separately.

Run `python3 -B experiments/http/verify.py` from the repository root to
check the published HTTP trials, including runtime identity, socket
counts, fixed workloads, orders, comparisons and the
[worker-count chart](wide/results/intel-followup/echo-width.svg).
This takes Python 3.11+ and uses only local data.

[Compare machines and outcomes](wide/REPLICATION.md). Among 55
uncapped settings common to all three machines, two short Hyper server
tests passed all four limits in both orders on each machine. Nine used
less combined CPU and served more replies per second in all six
comparisons of medians.

Build the [offline comparison page](EXPLORER.md) with
`python3 -B experiments/http/explore.py`. Choose the endpoint and
connection layout, check the two orders separately and download the
individual launches for the selected comparison.

**[Graviton3 uploads and proxy reuse](wide/results/arm-transfers/README.md)**
show why worker count matters. At 32 workers, Unslow served 74% more
uploads/s and saved 39% combined CPU. Against the fastest stock pool
(16 workers), Unslow served 6.5–7% more at 16% less CPU, but p99.9
rose 68–88%. With 20 clients through Pingora, even full connection
reuse on both legs left a 75% throughput loss.

**[8 GiB uploads, downloads and streaming echo](wide/results/intel-bulk/README.md)**
on 32 Intel vCPUs used the same server with two clients, released oha
and checked Hyper. At 32 workers, Unslow served uploads and echo faster
with lower combined CPU and p99 in **64/64** pairs. Downloads ran faster
and used more CPU in **32/32** pairs. Eight stock workers still beat
32 Unslow workers on throughput in 62/64 upload and echo pairs.
All 49,152 connections carried at least 784 requests.

**[How much survives tuning both runtimes?](wide/FOLLOWUP.md#choosing-the-fastest-width-on-a-different-order)**
On a 32-vCPU Intel guest, choosing the fastest pool on one order
seed and evaluating it on the other gave 16 workers for the basket
service with child tasks. Compared with Tokio, Unslow used 21–22%
less combined CPU per reply and served 21–22% more requests/s.
For echo, both picked eight workers and the throughput advantage
disappeared. [Pingora with per-client upstream keys](wide/results/intel-proxy/README.md)
used about 27% less combined CPU at 16 workers, with a smaller
throughput gain. Changing how applications assign connections can
reverse these results.

**[Rebuilding the actual oha client](wide/results/intel-clients/README.md)**
on Unslow shortened the full process time on 64 KiB uploads, downloads
and echo in all 96 matched pairs on 32 Intel vCPUs. Every one used
more combined CPU. We checked 43,008 HTTP/1.1 sockets at the server.
Every socket carried at least 23 calls.

**[Serving the basket at a specified rate](wide/results/intel-service/README.md)**
gave a different result. At 125,000 requests/s with eight child tasks,
Unslow saved CPU but p99 rose. At 50,000 requests/s Unslow cost more
CPU with both handler designs. The paced tests use the released oha
client and a TCP catalog in a separate process.

**[Check worker count first](wide/results/intel-followup/README.md).**
Eight stock Tokio workers used less combined CPU than 32 Unslow workers
on the same 32 Intel vCPUs in all 16 echo pairs. The proxy and basket
experiments give different results. At 128 clients, the pooled Unslow
Pingora proxy improved throughput, combined CPU and p99 with either
upstream policy at 32 workers. At 20 clients it increased p99.

**[32-vCPU Intel follow-up](wide/results/intel/README.md)** · In the
longer randomized echo test, a 32-worker Unslow server handled 43–45%
more requests/s with 6.5–7.4% less combined CPU and 46–48% lower p99.
The CPU advantage reversed under lighter offered load. The smaller
guest results below use separate versions and CPU assignments.

**[32-core AMD repeat](wide/results/amd/README.md)** · Longer echo
delivered 48–51% higher throughput, about 5–6% lower combined CPU and
43–44% lower p99. Three of 16 individual pairs had higher p99.9.
The basket service with child tasks passed all four limits in 16/16
pairs when the server could use all CPUs. Giving the service its own
16 cores changed the throughput gains to +1% and −3%.

**[32-core Graviton3 repeat](wide/results/arm/README.md)** · Across the
two randomized sequences, longer echo used about 27% less combined
CPU, delivered 34–37% more replies/s and halved p99. In the worst
pair p99.9 grew to 3.55× the stock value. With a shared upstream
pool, Pingora opened many more origin sockets at 128 clients and
lost throughput.

**The repeatable saving on the eight-vCPU Linux guest was server CPU for
uploads.** With four server workers, changing the executor saved 15–17%
of the web process CPU per successful 64 KiB upload in two runs using the
released oha client. Overall request rate was within 3%. The second run's
p99 rose 6%. Switching the client to Unslow was usually slower.

There are three different integration tests here.

- [Hyper application](src/application.rs) runs the same Rust request and
  client bodies using either import. A basket goes to another process
  over TCP between input validation and arithmetic. We also test streamed
  echo, uploads with byte validation and downloads.
- [oha 1.5.0](oha/README.md) builds the load generator itself against
  both executors. Its unmodified executable also serves as an independent
  source of load for the server tests.
- [Pingora 0.9.1](proxy/README.md) handles HTTP requests in a real
  reverse proxy with an independent origin and client. Its upstream
  callback checks which runtime is actually polling it.

The numbers below are medians of eight changes within matched blocks.
Each row compares new processes doing the same amount of useful work.
Lower CPU and response times are better. Total CPU includes the server,
client and, where applicable, price process. See [methods and replay](METHODS.md)
for the version pins, CPU masks, barriers, latency definitions and limitations.
The [connection audit](KEEPALIVE.md) checks keep-alive against accepted
socket counts for each peer, including the independent upstream proxy pool.

## Four web workers, change only the server runtime

| Load | Route | Server CPU | Total CPU | Responses/s | p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| Checked client | Upload | −17.3% | −6.1% | −3.2% | +3.0% |
| oha, first build | Upload | −17.3% | −6.8% | +1.0% | +0.3% |
| oha, second build | Upload | −15.1% | −4.8% | −2.3% | +6.0% |
| oha, first build | Basket with child tasks | −18.8% | −11.1% | +15.3% | +28.4% |
| oha, second build | Basket with child tasks | −20.1% | −11.5% | +16.0% | +30.8% |
| oha at 25k/s | Upload | −16.5% | −5.4% | capped | −11.2% |
| oha at 25k/s, triple duration | Upload | −17.8% | −9.6% | capped | +8.2% |
| oha at 25k/s | Echo | −12.8% | −5.1% | capped | −11.9% |
| oha at 25k/s, triple duration | Echo | −15.6% | −5.7% | capped | −1.3% |
| oha at 25k/s, triple duration | Basket | −1.3% | +1.5% | capped | +22.5% |
| oha at 25k/s, triple duration | Basket with child tasks | −4.2% | +0.4% | capped | +98.3% |

Total CPU fell in all 16 maximum-demand oha upload pairs and in all
16 maximum-demand child task pairs across the two builds. The latency
changes were less consistent. For example the longer
paced upload series had **13.9% higher p99.9**. The longer echo run still
used less CPU with only a small p99 change. These are loopback results.

The checked client validates each response against an independent oracle.
With that client the ordinary pooled basket path reduced throughput 14.9%
and increased total CPU 2.6% and p99 40.6%. On the single-thread path,
changing the server saved 11.3% and 6.7% of combined CPU across the two
builds and increased throughput 9.0% and 8.3%. Its p99 rose about 24% in
both. An application with a response-time target needs both measurements.

## When placement mattered more

The `fork` route spawns eight child tasks to price the eight line items.
The `quote` route computes the same answer directly. We also tried a
separate event loop per worker and assigned each accepted connection to
one loop for its lifetime. Both schedulers ran both layouts.

| Longer fork run | Total CPU | Responses/s | p99 | p99.9 |
| --- | ---: | ---: | ---: | ---: |
| Pooled Tokio → one Unslow loop per worker | −19.4% | +23.8% | −18.1% | +16.8% |
| Pooled Tokio → one Tokio loop per worker | −23.7% | +29.9% | −23.7% | −15.7% |
| One loop per worker, Tokio → Unslow | +5.5% | −0.4% | +11.0% | +30.3% |

Changing the setup alone reproduced the gain with stock Tokio. On this
workload the Unslow version gave back part of that gain. Even placing
the client connections on their own loops had mixed results. The longer
64 KiB echo test with a stock server and sharded Unslow client saved
10% total CPU over the pooled Tokio client and cut p99 21.6%, while
1 MiB throughput fell about 19%.

## Evidence

The [first archive](results/) contains 528 timed trials with 8,994,816
successful requests. The [placement and replication archive](results/placement/)
adds 1,344 trials with 33,505,280 requests. [Rebuilt oha](oha/results/)
adds 352 trials and [Pingora](proxy/results/) adds 128. Each report
retains every scheduled trial. In particular the short runs with nonzero
guest steal are included. The stages used different build and time
windows on the same shared guest.

For the standard joint CPU, rate, p99 and p99.9 limits, see the
[first screen](results/screen.csv) and [placement screen](results/placement/screen.csv).
These screens compare ratios of medians. The tables above use paired
percentage changes. The raw records retain each individual pair.
The [separate tracing runs](results/placement/calls.csv) show different
waiting behavior. They include startup and teardown, and tracing itself
can change how often threads wake. They do not establish syscall rates
during the timed experiments.
