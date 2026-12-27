# Confirming the upload result at different worker counts

On [Graviton3](results/arm-transfers/README.md), choosing the fastest
pool size on one order and measuring it on the other left all 16
upload pairs ahead on both CPU and rate. With 32 Unslow workers versus
16 Tokio workers, CPU per reply fell 16% and rate rose 6.5–7%.
The cost was higher p99.9 in 15 of those pairs. For streaming echo,
the selected Unslow pool saved CPU but lost throughput in 15 pairs.

On [Intel](results/intel-transfers/README.md), both randomized orders
favored Unslow at 32 workers on the two saturated workloads. Smaller
pools had higher peak throughput. Selecting the fastest width on a
different order left neither workload ahead on all four limits.

The [first 32-vCPU studies](README.md) suggested that saturation,
worker count and hardware could each change the interpretation. Some
of the original upload trials lasted just 60 ms. This follow-up fixes
the exact work, runs longer and gives stock Tokio the same opportunity
to use a smaller pool. Here we change only the server. Use the
published oha 1.5.0 executable and the single release build of the
HTTP experiment on each guest.

## Fixed design

| Condition | Body | Requests | Demand |
|---|---|---:|---|
| Upload | 64 KiB POST, two-byte acknowledgment | 131,072 | Maximum |
| Echo | 64 KiB POST, same bytes streamed back | 131,072 | Maximum |
| Paced upload | Same as upload | 32,768 | 25,000/s, latency corrected |

Each unpaced process sends 8 GiB of body bytes. The paced input is
2 GiB over a nominal 1.31 seconds. All arms use 128 HTTP/1.1 client
lanes. Check every status code, response byte totals, completed
requests, one accepted socket per lane and the range of calls per
socket. Keep every recorded trial, including trials with nonzero
steal ticks. A failed identity or work check stops the run.

* Give the server all 32 CPUs and vary its pool size over 4, 8, 16
  and 32 for both runtimes. oha uses the same subset of 12 CPUs as
  the original `oha32`. The processes compete for CPU on loopback.
* Use seeds 261227335 and 261227336 with eight blocks per seed.
  Shuffle route order in each block. Each executor and pool width
  combination appears once in every position and immediately precedes
  every other combination once per route per seed.
* Compare the runtimes within block at each width. At saturation,
  report the [four existing limits](../screen.py) and the effect of
  omitting each whole pair. At fixed demand, report the CPU and
  latency costs without a throughput win test.
* At saturation also choose the fastest width per runtime on one
  seed and compare those two on the other. Repeat in reverse. Use
  the median request rate, breaking exact ties in favor of fewer
  workers. The two directions reuse the observations. Keep each
  machine separate. Neither order variation nor changing the worker
  count estimates variation between guests of the same type.

## Collect and replay

Start from a clean checkout on Linux with 32 available vCPUs. See
[the prerequisites](README.md#reproduce). The harness checks the
application and oha hashes, logs worker count, affinity and build
details, and keeps user CPU, system CPU and context switches from
both endpoints in the exported records.

```sh
set -eu
bash experiments/http/wide/further.sh build
for s in 261227335 261227336
do
  bash experiments/http/wide/further.sh transfers "$s"
  gzip -n9 "target/wide/transfers-$s.jsonl"
done
cd experiments/http
python3 -B -m wide.transfers ../../target/wide
python3 -B -m wide.transfers ../../target/wide --check
```

For archived results, use only the last command with the corresponding
archive folder. The primary rate uses oha's work interval. The reported
`process_rate` in the per-configuration tables also counts client process
startup and exit. Total CPU per completed reply always includes both
processes. p99.9 is a process percentile, separate from the largest
observed latency.
