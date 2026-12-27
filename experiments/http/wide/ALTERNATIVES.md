# Which wins survive tuning the comparison?

Across 212 Unslow configurations, 37 met all four limits
against their matched Tokio control in both randomized orders.
Ten used less CPU and served more requests per second than **every**
tested stock alternative in both orders. None passed all four limits
against every alternative.
The result depends on what you want to hold fixed.
For example, four stock workers can spend less CPU per request while
serving less than half the traffic of 16 Unslow workers.

## How much the comparison changes

Each line counts configurations on the 32-vCPU guests. A configuration
here specifies the machine, study, endpoint, workload, client, pool or
event loops, and worker count. Every included workload has at least
two controls per runtime in its own randomized blocks. **Matched**
uses the corresponding control. **All** requires the result against
each of the other runtime's controls. Both columns require the result
in both orders. Several configurations share the same reference launches.

| Candidate | Changed endpoint | Tested | Less CPU and faster, matched | Less CPU and faster, all | Pass, matched | Pass, all |
|---|---|---:|---:|---:|---:|---:|
| Unslow | Server | 132 | 45 | 5 | 25 | 0 |
| Unslow | Client | 48 | 12 | 4 | 6 | 0 |
| Unslow | Proxy | 32 | 8 | 1 | 6 | 0 |
| Unslow | All | 212 | 65 | 10 | 37 | 0 |
| Tokio | Server | 132 | 15 | 6 | 0 | 0 |
| Tokio | Client | 48 | 8 | 6 | 2 | 1 |
| Tokio | Proxy | 32 | 13 | 5 | 5 | 0 |
| Tokio | All | 212 | 36 | 17 | 7 | 1 |

CPU is user plus system time across all measured processes per
completed request. Faster means a higher rate. The two direction columns
require any strict improvement on both. A pass requires at least 5%
less CPU, at least 5% higher rate and regressions of at most 5% in
p99 and 10% in p99.9. Reverse comparisons apply the same rule with
Unslow as the denominator. A failure in one direction need not
give a pass in the other.

### Read the results against an operating goal

* **Keep 16 workers.** The [Intel basket server](results/intel-followup/README.md)
  queried a price process and spawned eight children per basket. Unslow
  used 21–22% less combined CPU and served 21–22% more replies/s than
  Tokio, with lower p99 and p99.9 in both orders. Both runtimes were
  fastest at 16 workers. At four workers Tokio used less CPU. Comparing
  Unslow 16 to Tokio four instead, CPU rose **17%** while throughput
  rose **110–116%**. A service needing above 200k replies/s would
  exceed the throughput measured on four Tokio workers.
* **Include the slowest replies.** On [Graviton3 uploads](results/arm-transfers/README.md),
  32 Unslow workers used 8.3–9.0% less combined CPU than the cheapest
  stock pool (eight workers) and served 6.5–7% more requests/s than the
  fastest (16 workers). Against the latter, p99.9 grew from 1.33–1.41 ms
  to 2.23–2.66 ms. An application with a 2 ms p99.9 limit would rule
  out that change.
* **Tune for throughput.** Among four Intel [Pingora pool widths](results/intel-proxy/README.md)
  with 128 clients and per-client upstream keys, both runtimes were
  fastest at 16. Unslow saved 26–27% CPU against that control and
  7.7–8.1% against the least costly stock pool, four workers. Even
  against the fastest stock rate it served 6.5% more requests/s in
  one order and 1.7% more in the other. Only the first clears 5%.
* **Start with an eight-worker control.** In the [Intel transfers](results/intel-bulk/README.md),
  using Unslow in place of Tokio at 32 workers saved CPU and increased
  rate on uploads and echo. Eight Tokio workers used less CPU than
  32 Unslow workers in every one of those pairs and beat their rate in 62/64.
* **Check which endpoint changed.** In the initial Graviton3 client
  experiment, a pooled Hyper client on stock Tokio, exercising a
  separate basket server with child tasks, saved at least 9% CPU and
  served over 19% more requests/s compared with either Unslow
  client layout in both orders. The price service and server stayed
  on stock Tokio.

## Reading the replay

The [table](results/alternatives.csv.gz) retains the comparison labels
and the strongest reference for each metric. For example, `rate_against`
is the configuration with the highest median rate. `total_cpu_ns_against`
has the lowest CPU per reply. These may differ. The method tests a
single candidate against each real configuration. No process is
credited with achieving all the best rates and costs at once.

Use [the explorer](../EXPLORER.md), select an uncapped workload and
expand **Compare with other Tokio setups**. You can see the measured
alternatives in each order. Compare the saturation tests with
[results at fixed demand](results/intel-service/README.md) before sizing
a pool. Knowing a server's maximum throughput does not predict
cost or latency at a lower arrival rate.

This retrospective check uses only controls measured together.
It excludes fixed-rate cases, single-configuration blocks, comparisons
across hosts or studies, and changes of application or upstream policy.
The initial study and server placement compare worker pools and
per-worker event loops. Pool width studies compare worker counts.
The actual oha builds compare implicit and explicit configuration.
Their two stock builds both use 32 workers. The default Unslow build
has reserves. The [held-out analysis](FOLLOWUP.md) selects the
fastest setup on one order and evaluates it on the other. It answers
a different question.

From `experiments/http` run `python3 -B -m wide.alternatives --check`.
The [tests](../test_alternatives.py) compare the summary to the
independent pairwise results for every control and both directions.
