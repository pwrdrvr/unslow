# Controlling the server width and the client runtime

A high worker count can hurt a baseline. To test whether a smaller
stock pool would do as well, hold the CPU masks, connections, user code
and fixed work constant within each route, and change only pool width
and scheduler. This follow-up was designed after seeing the first
Intel run. It is a separate collection from those [initial data](results/intel).

* **Width.** For the saturated 64 KiB echo test choose either Tokio or
  Unslow with 4, 8, 16 or 32 workers, on the same 32 allowed CPUs. A
  released oha process uses 12 of these CPUs. For the basket service
  with eight children, use 4 or 16 workers on the same 16 CPUs. The
  checked Hyper client uses a separate 12 and pricing uses four. The
  server executable asserts the requested worker count from the runtime
  metrics. The launch tests independently verify the worker argument
  and taskset mask.
* **Placement.** With the same jobs, test the full-width pools and
  one event loop per worker for both schedulers. Each echo process
  handles 65,536 exchanges. Each basket process handles 131,072.
  Both use 128 persistent client connections.
* **Upstream sockets.** Compare both 32-worker Pingora pools on
  20 and 128 downstream connections. The proxy can use all CPUs.
  The checked client and origin can use eight each. All 40,960
  replies have 256 bytes. We vary the shared and per-client upstream
  key as in the [connection study](../KEEPALIVE.md). For each launch
  the sum of new upstream opens during warmup and measurement has
  to match accepted sockets at the origin. Keep every outcome, even
  when sockets turn over.
* **Actual client.** [Build oha from source](../oha/README.md) twice
  per runtime with the original main attribute and an explicit 32-worker
  attribute. This is a direct application dependency substitution.
  The stock Tokio server uses 16 CPUs and the client can run on all 32.
  The application source is unchanged within each pair. The default
  Unslow configuration uses 128 workers on this mask, while stock uses
  32. Both explicit builds use 32. A separate build-time entry probe
  checks the handle type, worker count and child context. This
  comparison is independent of using the published oha release to
  drive different servers. It uses 32,768 requests per route or
  1,024 for the 1 MiB echo, with 128 connections or 32 respectively.
  The preflight runs one whole block at these same request counts.
  In oha 1.5.0 the HTTP/1 tasks share a request counter. At 512
  requests, a 128-lane smoke test exhausted that counter before all
  tasks opened sockets. The measured runs still require exactly one
  accepted socket per requested lane. Failed validation stops collection
  and leaves the last record for diagnosis. Replay requires the complete
  plan and rechecks every record.

## Choosing the fastest width on a different order

For the [Intel server](results/intel-followup/README.md) and
[Pingora](results/intel-proxy/README.md) runs we added a second
analysis after collection. Choose each runtime's fastest pool
by median replies per second on one seed, then compare only those
choices in the other seed. Swap roles. The same rule selects between
one pool and one current-thread runtime per worker in the separate
placement experiment. Never select across experiments.

| Application | Choices in both directions | Total CPU per reply | Throughput | Pairs passing all four limits |
|---|---|---:|---:|---:|
| Echo, pool width | 8 workers each | −0.5 / −1.0% | −3.2 / −1.3% | 0/16 |
| Basket with eight children, pool width | 16 workers each | −22.0 / −21.4% | +22.1 / +20.5% | 16/16 |
| Echo, placement | Stock event loops vs Unslow pool | −0.1 / −1.3% | +2.8 / +1.5% | 0/16 |
| Basket, placement | Event loops for both | +11.9 / +11.9% | +10.6 / −0.7% | 0/16 |
| Pingora, per-client upstream keys | 16 workers each | −26.5 / −27.2% | +1.7 / +6.5% | 7/16 |
| Pingora, shared upstream key | Stock 16 vs Unslow 16 or 8 | −19.8 / −27.7% | −1.2 / −7.1% | 2/16 |

These are ratios of medians, first using the lower seed to choose,
then the higher seed. The [full table](results/held-out.csv) also
gives medians of paired changes and both tail limits. Each sweep used
two orders on one machine. The swapped comparisons reuse those data.
Run `python3 -B -m wide.holdout --check` from `experiments/http`.

## Scheduling and replay

Two independently randomized eight-block sequences run per study.
Seeds 261227325 and 261227326 cross the placement options, 261227327 and
261227328 compare the real clients, and 261227329 and 261227330 control
pool width. Seeds 261227331 and 261227332 cross the proxy settings.
Engine labels and row order are randomized independently.
The eight-configuration plan has each ordered pair as immediate neighbors
once in eight blocks. Four-configuration plans have each twice. Results
are compared within a route and seed. Neither scheduler nor a winning
width was selected by dropping individual launches.

After the [first upstream check](results/intel-followup/README.md)
we added seeds 261227333 and 261227334. This separate collection keeps
128 downstream clients and 40,960 responses per process and changes
only the number of Pingora workers (4, 8, 16, 32) at fixed affinity
for both upstream keys. Run `bash "$study" proxy-width` after the
proxy build. Compress `target/wide/proxy-width.jsonl` as below, then
use `python3 -B -m wide.proxy_width ../../target/wide` from
`experiments/http`. Pass `--initial` to check the subset with no
additional opens in the original `upstream.jsonl.gz`.

Use the [main prerequisites and interpretation](README.md). Build on an
idle Linux guest with 32 vCPUs. The two studies use the same server
sources. Allow a fresh output directory for each host.

```sh
set -eu
study=experiments/http/wide/further.sh
bash "$study" build
bash "$study" placement
bash "$study" width
# Requires CMake and the other Pingora build prerequisites.
bash experiments/http/wide/stages.sh proxy-build
bash "$study" upstream
bash "$study" actual-build
for s in 261227327 261227328
do
  bash "$study" actual "$s"
done
gzip -n9 target/wide/*.jsonl
cd experiments/http
python3 -B -m wide.width ../../target/wide --placement
python3 -B -m wide.width ../../target/wide
python3 -B -m wide.client ../../target/wide
python3 -B -m wide.upstream ../../target/wide
```

Pass `--check` to the report commands to verify previously generated
comparisons. A fresh host for just the client needs `build`,
`actual-build` and both `actual` steps.
