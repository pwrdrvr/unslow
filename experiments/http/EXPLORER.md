# Replaying the HTTP comparisons offline

[Download the ZIP](https://github.com/pwrdrvr/unslow/raw/refs/heads/main/experiments/http/wide/results/unslow-http.zip), extract
`unslow-http.html` and open it in a browser. It contains 8,224 launches
in 257 comparisons. No dependencies are needed to view the results.

All clients ran on the same guest as the service. **Disjoint** in
the explorer refers to CPU affinity within one machine. The
[placement audit](DEMAND.md#all-of-these-clients-ran-on-the-server-guest)
explains what the shared setup can and cannot establish.

**Read the badges as a joint check.** An uncapped configuration can
serve more requests per second and still show a loss if CPU per reply
or either tail grows too much. Fixed-rate cases have a separate label.
Use the [load analysis](DEMAND.md) to evaluate each outcome on its own.

[![Unslow and Tokio serving a basket request on the Intel guest](wide/results/explorer.png)](https://github.com/pwrdrvr/unslow/raw/refs/heads/main/experiments/http/wide/results/unslow-http.zip)

To verify the archive and generate your own copy, run these commands
from the repository root with Python 3.11 or later.

```sh
python3 -B experiments/http/verify.py
python3 -B experiments/http/explore.py
```

Open `experiments/http/target/unslow-http.html` in a browser. The HTML
contains the styles, code and observations. It needs no server or
network. The links to the raw files and methods go to GitHub.
The verifier rebuilds the page from the raw files and checks it against
the HTML in the ZIP, independently of compression settings.

## Where to start

* **Service with a dependency.** On Intel choose Basket · 8 child tasks,
  Web server, Server widths · 16 workers. The separate TCP price process
  has dedicated CPUs. Change the worker count or switch to Server
  placement to see the cost of using a pool and an event loop per worker.
* **Keep-alive.** Choose Upload · 64 KiB, Web server, Transfer widths.
  At maximum demand compare eight and 32 workers with the same 32 CPUs
  available to the server. Check the acceptance counts beneath the chart.
  Select the paced version for controlled demand.
* **Changing the load generator.** Choose the HTTP client on Intel.
  Client builds changes oha itself. Initial changes a separate Hyper
  load generator with checked replies. The server stays on Tokio.
* **Changing the server.** Select Web server on Intel, then Upload,
  Download or Echo and 8 GiB streams. Compare either oha or Hyper at
  8 and 32 workers on the same CPU set.
* **Accounting.** On the same 32-worker upload, choose **More metrics**
  above the bars. Compare Server system time, Server switches and Client
  CPU. Across both clients the server used less system time but switched
  more often in all 32 pairs. Repeat on Download to see system time rise.
  The CPU, switches and latency table gives absolute values by process.
* **Proxy.** Select Pingora for the shared upstream pool or for a
  separate pool key per client where available. Its accepted sockets
  belong to the origin. Watch for extra opens after warmup.
* **Across machines.** Choose Echo, Web server, Long echo and expand
  Compare machines. The same configuration is available on Intel,
  AMD and Graviton3. The [replication summary](wide/REPLICATION.md)
  compares both orders on all three.
* **Choice of baseline.** On the opening basket example, expand
  **Compare with other Tokio setups**. With 16 Unslow workers selected,
  CPU per reply falls about 22% against 16 Tokio workers but rises 17%
  against four. Unslow served over twice the requests/s of the four-worker
  pool. Choose another setup in the list to change the Unslow side.
  The [comparison table](wide/ALTERNATIVES.md) repeats this check across
  the eligible workloads.

## Units and coverage

Each setting has two independent launch orders on the same machine.
Each order has eight blocks. A block supplies a Tokio and an Unslow
observation for that setting. Every timed HTTP launch in the 32-vCPU
archive appears once. The page excludes smoke runs, non-HTTP jobs,
eight-vCPU runs and synthetic timings. Comparisons with other Tokio
setups reuse the same observations in the same study. They keep the
worker CPU allowances, connection policy, request body and order seed
fixed. They cover uncapped tests with multiple configurations on each
runtime. The [selection study](wide/FOLLOWUP.md) covers the
separate question of choosing a width on a different order.

CPU includes user and system time from all roles per measured reply.
For a proxy the server columns describe the proxy, and the third
process is the origin. The third process in a basket trial supplies prices.
The tables use ratios of medians. Bars compare individual pairs.
A pass requires the [existing CPU, throughput and two tail limits](screen.py).
A colored dot summarizes classifications across orders. A paced rate
is a demand target and does not receive a throughput score.

The CSV button exports 32 rows for the selected pair of configurations.
Block and launch positions start at one in the CSV and at zero in the
raw JSONL. Time columns use the units in their names. CPU fields and
`switches` are per reply. The page multiplies switches by 1,000 for
display. `rate` is replies per second. `steal` counts machine-wide
guest steal ticks during the launch. `one` counts sockets with at
most one call. `opens` counts new Pingora origin sockets after
warmup. Unavailable measurements are blank. The source JSONL retains
the original integer counters, topology, CPU masks and program hashes.
