# Two randomized runs on 32 vCPUs

**Historical loopback study.** Every generator ran on its service's
guest, including the split panels. The [affinity audit](../DEMAND.md#all-of-these-clients-ran-on-the-server-guest)
found overlapping client and listener CPU sets in 5,984 of 8,224
launches. Use separate hosts for new service measurements.

The [replication table](REPLICATION.md) compares all 57 matched
settings, including two paced controls, on the three machines.
The [offline explorer](../EXPLORER.md) includes the later studies
and per-launch data.

The [comparison against other setups](ALTERNATIVES.md) checks each
eligible candidate against all the controls on the other runtime
measured with the same application and CPU allocation.

The [long transfer study](TRANSFERS.md) sent 8 GiB per launch over
128 persistent HTTP/1.1 connections. After tuning each pool for
throughput, [Graviton3 uploads](results/arm-transfers/README.md)
still saved 16% combined CPU and gained 6.5–7% in rate, but p99.9
rose 68–88%. On Intel the tuned stock pool was faster.

The [Intel width check](results/intel-followup/README.md) qualifies
the initial result. At the same 32-vCPU allowance, a smaller stock
pool could beat the 32-worker Unslow server on echo. The basket
service and Pingora proxy showed separate gains under load.

The [second Pingora study](results/intel-proxy/README.md) crosses
worker counts with two policies for the upstream pool. Compare
[configurations chosen on another launch order](FOLLOWUP.md#choosing-the-fastest-width-on-a-different-order)
to distinguish tuning effects from a change in executor.

The primary question is whether a result survives a change in machine
size and launch order. The [smaller study](../README.md) had four HTTP
workers, three client CPUs and one CPU for prices. We kept its useful
work and added a separate high-concurrency comparison.

[Intel results and replay](results/intel/README.md) give the direct
pool comparisons, individual passes and a 16× longer echo follow-up.
The [AMD results](results/amd/README.md) and
[Graviton3 results](results/arm/README.md) repeat those conditions
on 32 cores and add the proxy. On Arm the 32-worker pool saved
about 27% combined CPU in longer echo trials but lost three quarters
of the proxy throughput at 20 clients. The [follow-up protocol](FOLLOWUP.md)
crosses runtime choice with worker counts, group keys for upstream
sockets and an actual oha client built on each runtime.
The [real oha client](results/intel-clients/README.md) on 32 Intel
vCPUs raised the rate on 64 KiB bodies but spent more CPU per reply.

The [connection audit](audit.py) checks accepted sockets against each
prescribed client count. In `sockets.csv`, `accepted` is the server
accept count for direct HTTP and the **origin** count for Pingora.
The proxy can use a different number of upstream and downstream
connections. Blank per-socket ranges mean only totals were recorded.
The `directions.csv` files count direct improvements *within the same
pair*. For instance, `cpu_rate_p99` requires lower combined CPU, more
replies/s and lower p99 in that pair. `pass_limits` separately applies
the CPU, rate, p99 and p99.9 cutoffs. We leave these combinations blank
at a fixed offered rate.

## What varies

Each machine runs two independently seeded sequences of short, fixed-work
trials. Every trial launches new processes. Each seed uses eight blocks for
each HTTP setting and six for the scheduler controls. We retain all
completed blocks including any with nonzero guest steal. The two seeds on
a machine share a host, toolchain and build. They test variation from
order and time. They do not measure variation between physical machines.

The collector uses [a fixed plan](plan.py) and [balanced random orders](../orders.py).
For each block it shuffles the case order, including request type and
layout. For each HTTP comparison it also shuffles the configuration
labels and the rows of a balanced square in each cycle. This gives every
configuration equal exposure to each position and each directed neighbor.
For three scheduler configurations, the six permutations are shuffled
without replacement. Each configuration runs first in half of its
pairings. The seeds are `261227321` and `261227322`. Every JSONL row
includes the seed, case, position, block, configuration, CPU masks and
binary digests. The verifier reconstructs the complete ordered plan.

**A 32-vCPU guest can have 16 physical cores.** The test uses Linux's
reported sockets, cores and logical processors. It keeps SMT siblings
together when assigning different processes to disjoint sets. In the
four-worker repeat, each participating CPU is on a distinct core. No
individual thread is bound to a particular core. The controller and OS
can still run on any CPU. A mask of 32 gives that process all the CPUs
but leaves other processes free to compete for some of the same ones.

| Panel | Web / load / price CPUs | Purpose |
| --- | --- | --- |
| `repeat4` | 4 / 3 / 1, disjoint | External oha. Original counts and 32 connections on four routes. |
| `split` | 16 / 12 / 4, disjoint | Checked Hyper client, vary the web process. |
| `shared` | 32 / 12 / 4 | As above. Server can also use the load and price CPUs. |
| `oha32` | 32 / 12 / 4 | Released oha, maximum demand. |
| `pace32` | 32 / 12 / 4 | Released oha at 25,000 requests/s, corrected latency. |
| `client32` | 16 / 32 / 4 | Stock Tokio server. Vary the checked Hyper client. |
| `proxy1`, `proxy8`, `proxy32` | 1, 8 or 32 / 8 / 8 | Pingora with a separate HTTP origin in place of prices. |
| `jobs32` | One process on all 32 | Seven fixed scheduler workloads, including TCP echo. |

For HTTP, `T` and `U` use the stock Tokio and Unslow pools with the
same explicit worker counts. `S` and `H` use the corresponding
per-thread current-thread layouts. The configuration letter refers to
the **changed endpoint only**. On the non-proxy Hyper paths, one accept
loop hands connections off round-robin in the per-thread setups.
Pingora makes its own assignment. `repeat4` and `pace32` use just T
and U. `client32` changes the Hyper client, which differs from the
[actual oha client comparison](../oha/README.md).

The [longer transfers](TRANSFERS.md) repeat the upload and echo
workloads with 128 lanes while giving both runtimes smaller pools on
the same 32 CPUs.

Except for `repeat4`, all non-proxy HTTP settings use 128 connections
or 32 for the 1 MiB echo. The 64 KiB echo runs 8,192 exchanges,
the 1 MiB echo 1,024, upload and download 16,384 each, and each
basket route 32,768. Paced runs always use 16,384. When a service
doesn't fetch prices the corresponding mask has no price process.
Each basket sends one actual call over TCP, including when the
handler spawns eight children after receiving the price reply.
[Request definitions, validation and costs](../METHODS.md) carry
over from the original experiment.

[Pingora](../proxy/README.md) serves 20,000 checked responses on 20
persistent connections. The 32-worker setting also serves 32,768 on
128 connections. Every reply has 256 body bytes. The proxy callback
checks the selected runtime on the first upstream request. Its ordinary
pools and per-thread paths are separate comparisons.

In `jobs32`, `T` has 32 Tokio workers, `U` has 32 Unslow workers and
`R` has 128 Unslow workers with a 32-CPU polling target. The extra
workers are reserves. Jobs, client count, arithmetic, thread counts,
checksums, polls and move totals follow [the original controls](../../../scripts/bench.py).
The scheduler's `echo` workload uses TCP directly and cannot substitute
for the HTTP experiments.

## Reproduce

Use a clean Linux host with exactly 32 available logical CPUs, Python
3.11 or later, Rust, C and C++ toolchains, CMake, make, pkg-config, util-linux, curl and
the dependencies of the locked crates. Run from the root of the
[measured checkout](https://github.com/pwrdrvr/unslow/tree/e029518d8f89557900b53c15a6072296b0154fb4).
The shared script uses the published oha release for the guest
architecture and checks the executable digest. Smoke tests use separate
paths. Each collector refuses to overwrite a result. Only run one
stage at a time.

```sh
set -eu
study=experiments/http/wide/stages.sh
bash "$study" build
for stage in traffic server jobs proxy client
do
  if test "$stage" = proxy
  then
    bash "$study" proxy-build
  fi
  for seed in 261227321 261227322
  do
    bash "$study" "$stage" "$seed"
  done
done
gzip -n9 target/wide/*.jsonl
```

The optional longer echo test keeps the same executables. From the
reporting checkout, with those executables installed in the same
positions, run `python3 -B -m wide.long_echo target/long.jsonl` under
`experiments/http`. Gzip the output as `long.jsonl.gz` and save it with
the matching `traffic` runs. `python3 -B -m wide.confirm FOLDER`
checks the digests across the short and long tests and reports each seed.

From the reporting checkout, replay the collected files using
`python3 -B -m wide.replay FOLDER` and `python3 -B -m wide.effects FOLDER`
under `experiments/http`. Use `--check` to verify an existing report.

- `pairs.csv.gz` records the two process medians and the median, range
  and direction count of paired percentage changes. Higher rate is
  better. Other measures use lower values. HTTP total CPU includes the
  load and all service processes. Raw files retain user and system CPU
  and both kinds of context switches.
- `screen.csv.gz` uses ratios of process medians. The [joint screen](../screen.py)
  requires at least 5% less CPU and at least 5% higher rate with
  p99 at most 5% worse and p99.9 at most 10% worse. It shows individual
  pairs, omission checks and zero-steal pairs. The fixed-rate settings
  are excluded from this screen.
- `orders.csv.gz` separates the pairs where the changed configuration
  ran first from those where it ran later. `basket.csv.gz` compares the
  two ways of pricing the basket under a fixed scheduler and placement.
  The route order is randomized within blocks. Both versions make
  the RPC and calculate the same results. The URI differs by one byte.
  There is no claim that order alone caused the observed differences.
