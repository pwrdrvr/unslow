# Does the short transfer result last?

**[Intel results](results/intel-bulk/README.md)** · The longer run
confirmed both 32-worker Hyper gains. At eight workers, only one of
the 32 Hyper upload and echo pairs cleared all four limits.

The [common comparison](REPLICATION.md) found two 32-worker Hyper
server settings passing on all three architectures in both randomized
orders. Their process median windows lasted only 35–135 ms. The longer
[released-oha study](TRANSFERS.md) found a strong effect of worker count
on Intel for upload and echo. It did not include downloads.

This independent follow-up keeps the CPU assignments, payloads,
application code, checks and HTTP/1.1 keep-alive requirements. Each
launch measures 131,072 successful operations of 64 KiB on 128 lanes.
The changed endpoint is always the server. Each upload validates 8 GiB
and returns two bytes per response. Each download serves 8 GiB of body
bytes. Echo streams 8 GiB each way.

## Comparisons

Run the [balanced schedule](bulk.py) with seeds 261227339 and 261227340
and eight blocks each. Randomize route order inside each block. For
each route, put all eight configurations into one random order
balanced for position and immediate neighbors. Use a single release
server executable on all 32 logical CPUs. Both load generators use
the same subset of 12 CPUs as the original shared-CPU measurements.

| Factor | Levels |
|---|---|
| Server pool | Tokio and Unslow |
| Server worker count | 8 and 32 |
| Client | Checked Hyper using stock Tokio and released oha 1.5.0 |

Always compare the original pair within a load generator. The Hyper
client opens and warms each connection with eight exchanges before
measurement, sends sequence numbers and checks each reply. It assigns
a fixed amount of work per lane. The published oha release uses a
shared counter and includes connection establishment. It checks
statuses and aggregate bytes. The listener counts accepts and calls
per socket in both cases. These client differences travel together.
The experiment cannot identify the individual effect of warmup,
headers, response checks or scheduling.

Apply the existing [joint limits](../screen.py) at each matched width.
Also retain the 8 → 32 comparisons within each runtime and stock eight
against Unslow 32. Include every launch. The order report shows outcomes
with the changed server running first or later in its pair. The
[width study](FOLLOWUP.md) informed these choices. The eight-worker
case is a fixed control, without a search for the best pool on these data.

## Reproduce

Use the [32-vCPU prerequisites](README.md) and a clean checkout.
From the repository root run

```sh
set -eu
study=experiments/http/wide/further.sh
bash "$study" build
for seed in 261227339 261227340
do
    bash "$study" bulk "$seed"
done
gzip -n9 target/wide/bulk-*.jsonl
cd experiments/http
python3 -B -m wide.bulk ../../target/wide
python3 -B -m wide.bulk ../../target/wide --check
```

Use the current reporting checkout for replay. The Hyper client does
not provide the extra process clock measured around oha. In the
per-arm CSV, leave its `process_rate` field blank. For archived
comparisons use the last command with the corresponding results folder.
