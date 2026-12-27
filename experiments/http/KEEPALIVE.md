# HTTP/1.1 connection audit

**Client lanes are requests for concurrency.** A 512-request check
of oha 1.5.0 on 32 CPUs produced only 74 and 107 accepted sockets
for two builds configured for 128 lanes. We excluded that preflight
from timing. With 32,768 requests, the [four builds](wide/results/intel-proxy/oha-lanes.csv)
each used 128 sockets, with at least 150 requests per socket. The
measured direct runs require the full socket count for every launch.
The [subsequent timed series](wide/results/intel-clients/README.md)
met that requirement on all 384 launches. Its 43,008 sockets served
23–571 requests each. The client and server were separate processes.

**Proxy pools have separate lifetimes.** In the [proxy width study](wide/results/intel-proxy/README.md),
125 of 128 launches with a per-client pool key kept one socket per
client to the origin. Three each opened one extra. The shared pool
opened 1,138 during measurement over 128 launches, even though its
total number of origin sockets including warmup was slightly below
the number of client sockets.

The [subsequent Intel run](wide/results/intel-followup/README.md)
recorded per-connection counts in both direct and proxied traffic.
The direct server confirmed reuse on all 40,960 sockets across
320 launches. The proxy comparison keeps trials with additional
upstream opens and reports the exact-reuse subset separately.

**The direct server accepted one socket per configured client lane
in all 3,792 original trials.** This includes both the published oha
executable and the six local builds of oha. Across those trials we
measured 84,164,608 replies on 248,064 accepted connections, plus
1,273,856 warmup exchanges. The 32 longer Intel echo launches each
used exactly 128 connections for 131,072 requests. That is an average
of 1,024 replies per connection.

| Load generator | Trials | Measured replies | Expected lanes | Accepted sockets |
| --- | ---: | ---: | ---: | ---: |
| Checked Hyper client | 2,208 | 47,349,760 | 159,232 | 159,232 |
| Published oha | 1,232 | 30,605,312 | 78,336 | 78,336 |
| Rebuilt oha | 352 | 6,209,536 | 10,496 | 10,496 |

These are counts from [the original direct HTTP trials](connections-direct.csv)
on the small guest and the first Intel host. The checker compares **each
trial** with its plan before summing. Each basket connection also opens
one persistent TCP connection to a separate price process. In all
1,376 such trials it received exactly as many connections and calls as
the web process, with 93,184 total connections. There is no database
socket per request.

## How reuse is verified

* The [checked client](src/application.rs) connects once per lane,
  performs one HTTP/1 handshake and passes the same sender through the
  warmup and measured loop. Each request consumes the entire response
  before the next one. A broken connection fails the trial. There is no
  retry loop. The listener counts successful accepts and joins the
  connection tasks for a final request count.
* The [oha invocations](run.py) leave keep-alive enabled. The server
  accept count independently checks what actually happened. The first
  archives contain totals. A matching total alone cannot establish that
  every oha lane handled an equal share. The stricter replay rejects
  either too many or too few accepted sockets.
* The subsequent application build also sets `keep_alive(true)` explicitly
  and records the minimum and maximum calls on any connection and how
  many served at most one. The server reduces existing per-connection
  counts after the timing barrier. The checked client requires every
  socket to serve exactly the planned requests plus warmup. The price
  service must have matching counters. These additional fields are
  absent from older measurements.

## A proxy has two independent legs

The original [Pingora study](proxy/README.md) uses 20 persistent
connections from the checked client. Pingora can separately open, reuse
and retire sockets to the origin. The original description incorrectly
ruled out connection churn on that leg. [Replaying origin accepts](connections-upstream.csv)
found 14–178 sockets per trial for 20,160 requests including warmup.

In a separate build the [upstream callback](proxy/main.rs) counts a
new connection only when Pingora reports `reused == false`. It snapshots
that counter at the warmup and stop barriers. The two deltas must sum to
the independent origin accept count. We compare the default shared
pool with a second configuration that sets `HttpPeer::group_key` from
the downstream port. All sockets use the same pair of IPv4 loopback
addresses, so simultaneous clients have distinct keys. This isolates
reuse eligibility. It cannot force Pingora to keep a socket open.

| Upstream policy | Trials | Measured replies | Warmup opens | Measured opens | Trials with zero measured opens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared | 128 | 2,560,000 | 2,399 | 1,350 | 66 |
| Per client | 128 | 2,560,000 | 2,563 | 343 | 98 |

The [full breakdown](proxy/connections/connections.csv) retains all
four runtime layouts at one and four workers. These are two new seeded
eight-block series on another eight-vCPU guest. They use the same
published Pingora versions. Calls, byte checks and CPU masks match
the initial study. The proxy has an additional callback, so compare
arms within a series. The per-client **multi-thread** paths for both
engines opened exactly 20 upstream sockets at warmup and zero afterwards
in all 64 launches. The 343 extra per-client opens came from Pingora's
four-worker current-thread layouts. Those are separate measurements.

### When both legs kept the same 20 sockets

In the two four-worker multi-thread comparisons with a per-client
pool, changing only the runtime dependency reduced proxy CPU by 46%
and 43% and total CPU by 31% and 28%. Throughput rose 7% and 6%.
The median paired p99 moved −8% and −10%. The p99.9 changes were +10%
and −16%. The one-worker comparison instead lost around 21–23% of
throughput. See [all comparisons](proxy/connections/pairs.csv) and
[the joint limits](proxy/connections/screen.csv). The `fixed` label
in these files denotes the per-client key, not a guarantee of zero
opens. Grouping can also change queue contention and which socket is
used. This experiment cannot attribute the performance differences
solely to connection establishment.

### Longer runs changed the throughput conclusion

A final [64 trials](proxy/connections/long-connections.csv) on this
guest used 80,000 measured responses per process. All **32 per-client
runs** kept 20 upstream sockets throughout. Each of the 640 upstream
sockets handled 4,008 requests including warmup. All 16 per-client
pairs used less combined CPU with Unslow, but only nine delivered a
higher request rate. With the default shared pool, stock opened two
new upstream sockets during measurement across 16 runs and Unslow
opened 303. Of all the origin sockets in these longer trials exactly
one served only one request. It belonged to an Unslow shared run.

| Seed | Pool | Proxy CPU | Total CPU | Rate | p99 | p99.9 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 261227815 | Shared | −35.9% | −21.3% | −7.2% | +31.5% | +36.3% |
| 261227816 | Shared | −34.4% | −20.8% | −1.2% | +21.8% | +36.6% |
| 261227815 | Per client | −46.4% | −31.2% | +13.4% | −12.2% | −5.7% |
| 261227816 | Per client | −37.6% | −21.7% | −5.3% | +2.4% | +7.5% |

Each number is the [median of eight paired changes](proxy/connections/long-pairs.csv)
for Unslow relative to Tokio on the same policy. Lower CPU and latency
are better. The [joint check](proxy/connections/long-screen.csv) uses
ratios of process medians instead. The per-client comparison passed
that check in the first series and lost in the second. All launches
are retained, including 17 steal ticks out of 59,788 total guest ticks.
The comparison within Unslow between shared and per-client groups
passed in both series. Choosing a pool is a separate application change.

## Reproduce

From `experiments/http`, replay the saved evidence with Python 3.11+
and no build.

```sh
python3 -B keepalive.py --check
python3 -B -m proxy.reuse proxy/connections --check
python3 -B -m proxy.long proxy/connections --check
python3 -B -m unittest test_connections
```

For a fresh collection, follow the [proxy build instructions](proxy/README.md)
through `proxy.trial`, then run these commands in the same directory.
The shorter follow-up used the direct peer from `a6f84c1`. The longer
follow-up added explicit HTTP/1 keep-alive and the per-connection
summary in the peer. Both used the upstream callback and policy code
here. A fresh build includes the new peer in both series. Each archive
records all three executable hashes.

```sh
set -eu
mkdir -p target/data/policy
for study in reuse long
do
  case "$study" in
    reuse) seeds="261227813 261227814" ;;
    long) seeds="261227815 261227816" ;;
  esac
  for seed in $seeds
  do
    path=target/data/policy/$seed.jsonl
    python3 -B -m "proxy.$study" "$path" --seed "$seed"
    gzip -n9 "$path"
  done
  python3 -B -m "proxy.$study" target/data/policy
done
```
