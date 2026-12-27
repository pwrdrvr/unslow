# How much work should one task carry?

Try grouping independent CPU calculations when a caller already has them
all. Stop if the smaller number of tasks leaves too little parallel work
or if waiting for the last result in a group delays the first one.

At eight CPUs, grouping eight tiny items per task reduced Unslow's process
CPU by **68%** and elapsed time by **67%**. With 128 expensive items the
same change saved 2% CPU and **increased elapsed time by 357%**. The amount
of useful work and the order in which results were delivered stayed fixed.
Stock Tokio also benefited on tiny items, without that large expensive-work
penalty. Neither the original library nor its default settings change here.

Can the scheduler infer that there is still expensive work after seeing
a few slow tasks? A [follow-up with 12 policies](short/README.md) measures
that decision. A rule that cut elapsed time 68% on alternating tasks also
moved cheap work when all the expensive tasks ran first.

## The application change

The [original caller](../../examples/shared/work.rs) submits every item in a
wave before collecting the results in order. The [grouped caller](fanout.rs)
still uses `tokio::spawn` with either executor. It gives each child a short
contiguous range of IDs, returns an array of results and then consumes the
arrays in order. The last task processes only the real remaining items.
One fixed-size array avoids a new heap allocation for a result vector.
The call site needs no knowledge of owners, worker IDs or queue sizes.

This preserves the contract for **independent, already available, synchronous
calculations**. It changes where a panic or cancellation would take effect.
It can also delay observing the first result in a group. Do not use it to
combine unrelated I/O waits, requests with independent deadlines, or jobs
that must yield to one another. The caller never waits to fill a group.

The [generator](build.py) includes the same application body twice, with
the Rust import selecting stock Tokio 1.55.0 or Unslow
[af56442](https://github.com/pwrdrvr/unslow/tree/af564420bda4599733a58326b24287c29e12b94d).
The original, a size-one control with the new layout, and sizes 2, 4, 8
and 16 each ran on one, four and eight allowed CPUs. U1 uses one worker
per owner. U4 uses four workers per owner at the same CPU budget. The
[host](../bursts/order/host.txt) was an eight-vCPU Linux x86-64 guest.
Both studies used `taskset`, starting at CPU zero.

| Profile | Items | Items per wave | Arithmetic rounds per item |
| --- | ---: | ---: | ---: |
| tiny | 65,536 | 512 | 16 |
| skew | 65,536 | 512 | 1,024 |
| medium128 | 65,536 | 128 | 1,024 |
| costly | 4,096 | 128 | 18,000 |
| alternating | 8,192 | 128 | 8 for even IDs, 18,000 for odd IDs |

The historical name `skew` refers to the single producer. Every child
has the same cost in that profile. The alternating version modifies `compute` in both the
timed code and the untimed oracle. It retains the original fanout loop as
the reference. For every run, the executable checks each result by index
and the replay checks the expected sum and counts. Unslow's spawn count
includes the client. For 65,536 items at width 512 it falls from 65,537
to 8,193 at size eight.

## Paired results

Each row compares size eight with that executor's original caller. Each
percentage is the median of six within-block changes. The last column
counts blocks with all four quantities lower. Process CPU means user plus
system CPU per logical item. A logical latency starts just before submitting
the item's task, including its share of timestamping the group, and ends
when the caller observes that item in order. Poll durations and body finish
times are not measured separately.

| Profile | CPUs | Runtime | CPU | Elapsed | p99 | p99.9 | All lower |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| tiny | 8 | Tokio | −80.5% | −74.9% | −74.3% | −72.3% | 5/6 |
| tiny | 8 | U1 | −67.6% | −67.4% | −63.9% | −59.0% | 5/6 |
| tiny | 8 | U4 | −67.5% | −67.3% | −63.6% | −53.2% | 5/6 |
| skew | 1 | U1 | −12.4% | −12.4% | −8.2% | −8.9% | 6/6 |
| skew | 4 | U1 | −23.7% | −41.7% | −35.3% | −54.0% | 5/6 |
| skew | 8 | U1 | −12.2% | −35.5% | −28.4% | −72.8% | 4/6 |
| skew | 8 | Tokio | −51.7% | −58.5% | −52.9% | −46.4% | 5/6 |
| medium128 | 8 | U1 | −43.1% | +1.3% | +1.4% | −10.5% | 2/6 |
| costly | 8 | U1 | −2.2% | +356.9% | +294.9% | +293.6% | 0/6 |
| costly | 8 | Tokio | −3.7% | −3.0% | +6.1% | +6.0% | 0/6 |
| alternating | 8 | U1 | −9.1% | +421.5% | +360.8% | +361.2% | 0/6 |
| alternating | 8 | U4 | −8.4% | +414.6% | +346.6% | +353.8% | 0/6 |
| alternating | 8 | Tokio | −7.2% | −6.3% | +6.8% | +25.1% | 0/6 |

A fair executor comparison gives both the same change. On tiny at eight
CPUs and size eight, U1 versus Tokio saved 65.3% CPU and 27.5% elapsed,
with p99 down 17.0%. Median switches were 29.5 versus 916.5. On skew,
the CPU difference was only −0.4%, elapsed rose 2.4% and p99 rose 38.9%.
The full [summary](summary.csv) includes the size-one control. For example,
on medium128, size eight versus size one on U1 at eight CPUs saved 19.2%
CPU but took 43.7% longer. Changing the caller's layout alone matters.

## Why the smaller wave lost

A full wave of 128 items at size eight issues only 16 tasks. At the
default threshold of 32 the producer misses Unslow's early service sample.
The coordinator can still move delayed work. In the alternating series U1
went from a median of 6.48 busy CPUs to 1.13, with only 99.5 moves per
process in the grouped case. U4 also used just 1.13 CPUs. Keeping extra
workers parked does not help when no one activates them.

A second study varied the number of items in a wave. Each application
still used size eight. Both Unslow arms ran the same executable with
`overload_threshold` set before timing. The next table shows median
elapsed milliseconds for the **same 8,192 alternating items** on eight
CPUs. There can be a shorter final wave. Counts in parentheses denote
tasks per full wave.

| Width | U1 at 32 | U1 at 16 | Tokio |
| --- | ---: | ---: | ---: |
| 64 (8) | 93.13 | 93.59 | 45.34 |
| 120 (15) | 85.06 | 84.52 | 19.15 |
| 128 (16) | 78.77 | 24.33 | 15.83 |
| 129 (17) | 80.31 | 25.65 | 16.43 |
| 248 (31) | 64.59 | 18.12 | 18.08 |
| 256 (32) | 16.52 | 20.64 | 18.33 |
| 264 (33) | 22.36 | 18.03 | 23.24 |
| 512 (64) | 17.37 | 15.06 | 15.60 |

Lowering the threshold moves the discontinuity. It also changes general
overload behavior. At 128 items per wave it reduced median paired wall
time 69.4% for alternating, with CPU up 0.8%. For 1,024 rounds it reduced
wall time 62.0% but raised CPU 21.7% and p99.9 62.4%. This is evidence
against lowering the default just to address the 16-task case.

## Reproduce

[Grouping](data/groups.csv.gz) has 1,620 launches and
[depth](data/depth.csv.gz) has 1,152. Both use six shuffled blocks,
all six engine or configuration orders per case, and no exclusions. Group
sizes also occupy each position once per engine and case. The [grouping
binaries](data/groups.sha256) and [depth binaries](data/depth.sha256)
were built separately. Compare arms within each study. Guest-wide steal
ticks over all process windows were 75 of 156,847 for grouping and 1,702
of 103,369 for depth. Those ticks cover the subprocess lifetime on all
guest CPUs. Short runs on a shared VM can be noisy.

From this directory with Python 3.10 or later, verify both complete plans,
the uncompressed file hashes, checksums, process counters and report.

```sh
python3 -B study.py --check
python3 -B -m unittest
```

With the pinned Git revision, Linux CPUs 0–7, `taskset`, `shasum`, Cargo
and Clippy, repeat either experiment in a fresh target directory. Substitute
`depth` for `groups` in both commands to run the second one. The generator
can also be checked without a build via `bash build.sh groups stage`.

```sh
bash build.sh groups run
python3 -B study.py --replay groups --input ../../target/grain-groups/screen.csv
```

In the CSV, `grain=0` means the original loop. Fields ending in `_pct`
are paired changes. `test_` and `ref_` are separate medians, except for
the two guest tick fields which are sums. CPU is in nanoseconds per
item, elapsed and latencies are nanoseconds, and user and system times
are microseconds per process. `lower_all` requires CPU, elapsed, p99
and p99.9 all to fall in the same block. This is a workload study on one
guest. It does not set a general task size for applications.
