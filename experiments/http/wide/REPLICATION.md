# Which results repeated across machines?

Two short Hyper server workloads met all four limits in both orders
on each of Intel, AMD and Graviton3. Each passed in 44 of its 48
individual pairs. The longer released-oha echo test improved combined
CPU, throughput and p99 together more consistently, in 48/48 pairs.
It met the more demanding four limits in 34/48.

The [cost breakdown](../EXPLORER.md) shows lower server system time
and **more** server context switches per reply in each of the 48
longer pairs. Switches rose 3.7–5.2× on Intel, 3.1–4.0× on AMD and
1.5–2.0× on Graviton3. These are ranges of the individual paired
ratios. Neither process CPU nor switch counts identify the system calls
responsible for those differences.

This is a retrospective comparison of the same run plans. The
[full table](results/replication.csv) covers the 54 original uncapped
T/U and S/H settings, one longer echo confirmation, and two paced
controls. Each row holds the endpoint, placement, worker count, CPU
masks by role, client, payload, request count and concurrency fixed.
It uses the original two order seeds on each machine and keeps each
machine separate. The [later width and placement studies](FOLLOWUP.md)
answer different questions and are excluded.

## Reading the counts

* The 55 uncapped settings include servers, clients and proxies.
  Nine had lower combined CPU and higher throughput in every one
  of the six comparisons of medians. Two passed the four limits
  all six times. Twelve were classified as losses all six times.
  The other 41 cover mixed directions or results inside the bands.
* A pass needs CPU per reply down at least 5%, replies per second
  up at least 5%, p99 up at most 5% and p99.9 up at most 10%.
  The [loss test](../screen.py) includes either tail outside its
  band, a CPU increase over 5% or a throughput drop over 5%.
  Both cost and throughput use completed responses. CPU includes
  all processes. Each percentile belongs to one client process.
* The ranges below are minima and maxima of six changes computed
  from medians. In each comparison eight blocks ran on the same
  machine. There was one host per architecture for a given study.
  Intel provided two hardware threads per core. AMD and Graviton3
  each provided one. Each had 32 vCPUs. These ranges do not estimate
  uncertainty among physical hosts of the same type.

| Pooled server, 32 workers | Combined CPU | Replies/s | p99 | p99.9 | Median passes | Pair passes |
|---|---:|---:|---:|---:|---:|---:|
| Hyper echo, 8,192 | −30.4 to −10.2% | +18.3 to +115.2% | −69.9 to −15.5% | −71.5 to −15.5% | 6/6 | 44/48 |
| Hyper upload, 16,384 | −43.4 to −14.9% | +9.1 to +106.9% | −72.2 to −12.7% | −77.8 to −11.5% | 6/6 | 44/48 |
| oha echo, 131,072 | −27.0 to −5.0% | +34.1 to +50.8% | −52.3 to −43.8% | −31.0 to −2.5% | 5/6 | 34/48 |

In the two Hyper rows every one-block omission preserved the
median pass. Their process median windows lasted just 35–135 ms.
The checked Hyper client warmed each of 128 keep-alive connections
with eight requests before measurement. The released oha client
included connection establishment. All three settings used 64 KiB
messages and the client shared 12 of the server's 32 logical CPUs.
The longer test sent 8 GiB each way per process. The first AMD
combined CPU ratio was 0.950250, just outside the 0.95 limit even
though its change rounds to −5.0%.

A [separate 8 GiB Intel follow-up](results/intel-bulk/README.md)
used both load generators. The 32-worker Hyper results held on
longer runs. Downloading the same body cost more CPU on Unslow.

### Limits to portability

Changing workers or the endpoint can reverse the comparison.

* At eight workers on Intel the [longer oha echo](results/intel-transfers/README.md)
  failed both orders on p99.9. Eight workers gave the fastest
  median throughput among the four widths for both engines.
* In the initial panel, the 32-worker **Hyper client** uploading
  to an unchanged 16-worker server lost on all six comparisons.
  The direction of the server result should not guide client selection.
* Pingora's pooled 20-connection proxy with shared upstream keys
  lost six out of six at each of one, eight and 32 workers. Its
  [upstream pool](../KEEPALIVE.md) can open additional sockets
  during measurement. The proxy and web server are separate applications.
* The 16-worker pooled service with inlined arithmetic on dedicated
  CPUs lost all six comparisons. The [Intel tests of eight child tasks](results/intel-followup/README.md)
  found substantially lower CPU and higher throughput with Unslow.
  On that guest, placing one stock Tokio event loop on each worker
  saved even more CPU on the same forked handler.

From `experiments/http` run `python3 -B -m wide.replication --check`.
The matched seed and route checks reject a missing or repeated
machine. The [offline page](../explore.py) can also display the
six changes side by side. A zero in `pass_after_omission` means
no omission passed, and a blank means the request rate was capped.
