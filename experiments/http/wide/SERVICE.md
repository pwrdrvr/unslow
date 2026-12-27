# From a price lookup to an HTTP response

[Intel results](results/intel-service/README.md) show where the
CPU comparison changed sign and how both handlers fared at each load.

The [first results](results/intel-followup/README.md) show a pool
benefit with eight child tasks per basket at maximum load. Would a
server benefit at a specified rate? What if the application handles
the same small computations in the parent?

## Plan

Use a single release binary for the server and a separate price
process. Both runtimes use [the same async request body](../src/application.rs).
The server reads an eight-item JSON order, checks quantities, parses
the product IDs and makes a fixed-size TCP request to the
[in-memory catalog](../src/cart.rs). It verifies the reply ID, applies
quantity and membership discounts, rounds tax and returns JSON.
Each web connection has a persistent price socket. Both processes
record accept counts, total calls and per-socket extremes. The
catalog has 4,096 entries. There is no database or artificial delay.

A released oha 1.5.0 client sends the same basket on each request.
Check every status, total response bytes, completed jobs, one price
call per reply and the two socket counts. The separate Hyper client
in the first study checks varied baskets byte for byte. The oha
study instead keeps request and response sizes constant. The
`/fork` implementation spawns and joins eight child tasks per
response. `/quote` computes the same totals inline. The route name
differs by one byte.

On 32 vCPUs give 16 to the server, 12 to oha and four to prices.
The sets are disjoint and SMT siblings stay together. Keep 128
client lanes and 16 server workers. For each load level test the
two handlers on a Tokio pool, an Unslow pool and one event loop
per worker with each runtime. In the latter two cases a round-robin
acceptor assigns each socket once. The catalog uses stock Tokio.

| Demand | Target requests/s | Completed requests per launch |
|---|---:|---:|
| Light | 50,000 | 32,768 |
| Busy | 125,000 | 65,536 |
| Maximum | Uncapped | 131,072 |

Shuffle the three levels inside each block. At each level,
randomize all eight runtime, layout and handler combinations
together. Every combination appears once at each position and
immediately precedes each other combination once across eight
blocks. Use both seeds 261227337 and 261227338. Retain every
launch including any that falls behind demand.

At maximum demand apply the [four existing limits](../screen.py).
At a fixed request rate use oha's latency correction and report
achieved rate. Separately count pairs in which **both** launches
reach 98% of target, CPU per response falls at least 5% and p99
and p99.9 grow at most 5% and 10% respectively. CPU includes all
three processes. There is no throughput win test on paced traffic.
Compare changes separately for runtime, connection placement
and handler. Different blocks run on the same physical guest.

## Reproduce

Use the [32-vCPU prerequisites](README.md). From a fresh checkout
on the dedicated guest, run the following commands in sequence.

```sh
set -eu
study=experiments/http/wide/further.sh
bash "$study" build
for seed in 261227337 261227338
do
  bash "$study" service "$seed"
done
gzip -n9 target/wide/service-*.jsonl
cd experiments/http
python3 -B -m wide.service ../../target/wide
python3 -B -m wide.service ../../target/wide --check
```

The report checks the program hashes and reconstructs every
order before calculating costs, application controls, pairwise
sensitivity to order, demand checks and socket summaries. For
an archived folder only the last command is needed, with
`../../target/wide` replaced by the folder of interest.
