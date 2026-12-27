# Where to drive a one-owner TCP server

For an application that can stay inside `Runtime::block_on` with cooperative
tasks, start by trying `Builder::new_current_thread().enable_all()`. The
caller handles socket readiness and executes Unslow jobs. This choice kept
the [echo body](../../examples/shared/work.rs) intact. It removed nearly all
the context switches in a Linux loopback test. Tokio's own current-thread
runtime still used less CPU in 68 of the 80 paired comparisons.

A synchronous poll that blocks the caller also blocks the other Unslow
tasks. `separate_driver(true)` lets Tokio tasks and timers progress on
another thread. It cannot run those other Unslow tasks. The
[progress checks](../../tests/current_thread.rs) exercise a blocked caller
and a yielding child alongside a timer and TCP exchange. For overlapping
CPU work or independent progress between calls use a pool, and move
blocking operations to `spawn_blocking` when possible.

## Which placement changed the cost?

At 32 independent clients pinned with the server to one virtual CPU,
each process completed 16,384 checked requests. The table gives medians
over ten fresh processes per configuration. CPU is user plus system time.

| Scheduler | CPU µs/job | Jobs/s | User ms | System ms | Switches | p99 µs | p99.9 µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Tokio, one worker | 13.26 | 75,420 | 48 | 170 | 53 | 591 | 1,052 |
| Unslow, one worker and separate reactor | 20.25 | 49,385 | 81 | 262 | 63,026 | 1,721 | 2,343 |
| Unslow, caller and separate reactor | 20.60 | 48,544 | 82 | 260 | 63,223 | 1,730 | 2,499 |
| Unslow, caller and local reactor | 13.47 | 74,229 | 51 | 175 | 3 | 599 | 949 |
| Tokio, caller and local reactor | 12.04 | 83,076 | 44 | 159 | 2.5 | 543 | 1,026 |

Moving the Unslow worker's role to the caller while keeping a separate
reactor left most of the cost in place. Running the reactor on the caller
as well reduced system time by about a third. With all eight guest CPUs
available, median CPU went from 25.63 µs/job on the Unslow pool to
13.42 µs/job on the caller. Stock Tokio's caller used 12.73 µs/job.
These numbers include socket setup inside the workload, client work,
scheduling, arithmetic and replies. They do not measure an isolated
network stack or an external load generator.

[All medians](results/medians.csv) · [per-block comparisons](results/pairs.csv)
· [400 processes](results/timing.csv)

### Sensitivity to concurrency

Each number below is the median of ten **paired** percentage changes
for Unslow with a caller-owned reactor. Negative CPU and p99 values
are improvements. The table uses the paired ratios directly, so percentages
can differ from ratios of the separately reported process medians.

| CPUs available | Clients | CPU vs Unslow pool | Rate vs pool | p99 vs pool | CPU vs Tokio caller | p99 vs Tokio caller |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| One | 1 | −25% | +34% | −19% | +13% | +9% |
| One | 8 | −38% | +60% | −62% | +6% | +19% |
| One | 32 | −35% | +55% | −64% | +8% | +13% |
| One | 64 | −36% | +57% | −66% | +4% | +12% |
| Eight | 1 | −63% | +125% | −61% | +11% | +4% |
| Eight | 8 | −56% | +63% | −58% | +5% | +13% |
| Eight | 32 | −47% | +42% | −64% | +6% | +10% |
| Eight | 64 | −53% | +57% | −71% | +3% | +28% |

Against each Unslow configuration with a separate reactor, caller-owned
I/O reduced CPU, p99 and p99.9 in every block. Throughput rose in 80/80
blocks against the Unslow pool and 79/80 against the separate caller
configuration. Against the Tokio caller, p99 improved in only 17/80
blocks and p99.9 in 43/80. At 16,384 requests per process just 17
observations reach or exceed the reported p99.9 rank. All blocks remain
in the report, including eight process windows with nonzero guest steal
ticks. There were 9 such ticks out of 107,276 guest-wide ticks.

## Reactor diagnostics

A second experiment at 32 clients rotated two caller runtimes through the
default event interval, 1 and 6. On one CPU, forcing a reactor turn every
poll changed Unslow's median p50 from 389 to 73 µs and p99 from 599 to
1,178 µs. On the eight-CPU mask p99 changed from 490 to 1,289 µs. Six
turns did not reliably improve the tails. Keep the default as the primary
comparison. [Interval medians](results/sweep.csv) · [72 processes](results/intervals.csv)

In a separate [diagnostic build](results/diag.csv), the adapter is the
only stock task on the Unslow caller-owned reactor in this example.
Subtracting Unslow dequeues from stock worker polls therefore estimates
empty adapter turns. At 1, 8, 32 and 64 clients the differences were
32,769, 4,098, 1,025 and 33 respectively. Driver parks are distinct from
Unslow condition waits. Neither metric counts every nonblocking reactor
turn. Changes in the number of stock tasks would invalidate this proxy.

In a third, [traced replay](results/trace.csv), the 32-client pinned
Unslow pool and caller with a separate driver both made 37,121 epoll
calls. The two caller-owned reactors each made 1,158, including eight
zero-time checks. Unslow also made 1,158 futex wakes compared with
one on Tokio. Forcing an event interval of one on Unslow produced
36,992 epoll calls, all with zero timeout. These are whole-process
counts under `strace` 6.8 including warmup and teardown. Tracing can
change the schedule. A futex wake does not establish that any thread
actually woke or switched out.

### Can the adapter sleep one poll earlier?

The [early registration patch](early/park.patch) checks the inbox and
registers the adapter's waker as soon as the last task suspends. It
removed the extra empty turns in all the [counter checks](early/diag.csv).
The [144 fresh processes](early/processes.csv) gave a mixed result. At
one pinned client median paired CPU fell 4.0%. At 8 and 32 clients it
rose 1.6% and 2.8%. At 64 clients on the open mask CPU fell in all six
pairs, with a median change of −13.0%, but p99 rose 4.6%. We kept the
original simpler idle path. [Full comparisons](early/medians.csv).
The experiment used all six orders of base, patch and stock per setting.
The release clock and caller suites each passed 50 repetitions on the
patch. The timings contain no driver counter or syscall instrumentation.

### Can we drop the pool signal on an idle caller?

**Yes, when the reactor adapter has registered a waker.** The waker is
taken under the queue lock and signalled outside it. The worker condition
variable has no waiter in that mode. Native callers still share their
condition variable, and pool workers still get their usual notifications.
The [wake test](../../tests/current_thread.rs) alternates a sleeping
child and a fresh external submission for 32 rounds.

The isolated [trace](wakes/trace.csv) held the epoll count fixed and
changed whole-process futex wakes from 36,870 to 5 at one pinned client,
4,616 to 5 at eight, 1,158 to 5 at 32, and 42 to 5 at 64. The
[adapter counters](wakes/diag.csv) still show the empty turn. This
change is independent of the early-registration experiment.

In [144 untraced launches](wakes/processes.csv), all 12 pairs with one
client improved CPU, rate and p99. Median paired CPU fell 6.2% pinned
and 5.4% on the open mask. CPU changes at higher concurrency ranged
from −1.4% to +1.1% by setting. At eight clients on the open mask,
p99 and p99.9 rose 8.0% and 14.5%. Tokio still had the lowest
single-client median CPU in both masks. [All changes](wakes/medians.csv).

## Reproduce on Linux

The library is the source at [2663b42](https://github.com/pwrdrvr/unslow/tree/2663b425d23f4fef44047ab4f72e0c92992dfe8e)
with this directory's [additional setup paths](../../examples/shared/caller.rs)
in the benchmark. The guest had Ubuntu 24.04.4, Rust 1.97.1 and eight
AMD EPYC vCPUs. No reserves or optional I/O batching. Pinned means the
whole process uses CPU 0. Open allows the whole guest. Neither mode
gives the caller a private core.

Each process warms up with 2,048 jobs. The timed region uses 32 arithmetic
rounds per reply, one in-flight request per client, an individual expected
value check after timing and checksum `13639409967433822518`. Both server
and client tasks use the selected dependency. The checks require exactly
two Unslow tasks per client, zero movement and zero scheduler worker
threads for each caller configuration. The caller counts as one logical
worker. Standalone comparisons use a separate validator to keep pool
measurements distinct.

There are ten balanced orders of five placements and six balanced orders
of six interval cases. Every placement occurs equally in each position
and follows each other placement equally often. Each result records the
order and host CPU tick window around the whole child process. CPU
accounting inside the benchmark excludes runtime construction and warmup.
Use empty output paths. Commands are relative to the repository root.

```sh
d=experiments/caller
mkdir -p target/caller
cargo test --locked --all-features --test current_thread
cargo build --locked --release --features tokio --example compare
cp target/release/examples/compare target/caller/bench
python3 -B "$d/observe.py" trace target/caller/bench
python3 -B "$d/run.py" target/caller/timing.csv --binary target/caller/bench
python3 -B "$d/run.py" target/caller/intervals.csv --binary target/caller/bench --study interval
RUSTFLAGS="--cfg tokio_unstable" cargo build --locked --release --features tokio --example compare
python3 -B "$d/observe.py" driver target/release/examples/compare
```

Replay the saved measurements without Cargo or a guest.

```sh
cd experiments/caller
python3 -B -m unittest
python3 -B run.py --report results/timing.csv | diff -u results/medians.csv -
python3 -B run.py --report results/intervals.csv | diff -u results/sweep.csv -
python3 -B run.py --paired results/timing.csv | diff -u results/pairs.csv -
python3 -B variants.py early/processes.csv | diff -u early/medians.csv -
python3 -B variants.py wakes/processes.csv | diff -u wakes/medians.csv -
```

To try early registration, export this revision to a disposable copy,
apply `early/park.patch` at its repository root with `git apply`, and
build a second ordinary release example. Pass the two binaries to
`python3 -B experiments/caller/variants.py target/caller/early.csv --builds BASE PATCHED`
from the original repository. The stock control uses the first binary.
Use revision `0d27414` for that baseline. To test a second change,
replace the patched executable with its build in the same command.
Use `python3 -B experiments/caller/observe.py wakes BASE CANDIDATE`
for separate traces at all four client counts.
