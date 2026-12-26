# Socket batching on one owner

**Keep batching off when unrelated timers are important.** At 32 TCP
clients on a single vCPU, U1 spent 16% less process CPU per exchange and
halved socket p99 with batching on. But the p99 lateness of a separate
timer increased from 519 to 845 µs. Stock Tokio used less CPU and
had higher socket throughput under both CPU placements.

[Full tables](driver.md) · [build and source hashes](driver.json) ·
[clean release checks](driver-tests.txt) · [policy](../../docs/runtime.md#optional-single-owner-io-batching)

## What to try

With the `tokio` feature, the following changes just the builder. Set
`io_batching(false)` or omit it to keep the default. The setting has
an effect only with an enabled driver and one normal queue owner.
Additional reserve workers are allowed.

```rust
let rt = unslow::Builder::new_multi_thread()
    .cpu_budget(1)
    .threads_per_cpu(4)
    .busy_target(25)
    .enable_all()
    .io_batching(true)
    .build()?;
```

The driver always notifies the worker immediately. If one of its own
wakes leaves at least 24 tasks ready, the driver can wait briefly
before parking in the reactor again. This gives the worker a chance
to prepare more requests. Only the originating driver can consume the
hint. A busy lock, a drained queue or an unchanged poll count skips the
wait. The worker signals when it drains the queue. Shutdown also signals.
A wait asks the OS for 64 µs at most. Scheduling and lock reacquisition
can take longer. No task runs on the driver as a result of this option.

## Fixed exchanges

We used one release binary at `5c75e81` on an eight-vCPU x86-64 Linux VM.
The benchmark changes the builder before startup and reads a driver wait
counter from existing out-of-window snapshots. The [async body](../../examples/shared/work.rs)
is unchanged. Within each triple, all arms complete 16,384 checked
request/response exchanges with 32 arithmetic rounds on each server,
including client and listener setup in the timed window. The program
separately warms each pool, joins every TCP endpoint and verifies each
value after timing. Checksum is 13639409967433822518.

U1 uses one worker, U4 four workers with the same one-owner budget. Both
use an independent driver with or without batching. The stock control
uses one Tokio worker. Pin confines every thread to CPU 0. Open allows
all eight guest CPUs. Each cell reads **off / on / Tokio** at 32 clients
and gives medians over six fresh processes using all six orders.

| Placement | Pool | Process CPU ns/job | System ns/job | Thousand jobs/s | Switches | Socket p99 µs |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Pin | U1 | 10453 / 8761 / 5911 | 8623 / 7214 / 5117 | 95.7 / 114.1 / 169.3 | 64790 / 4138 / 52 | 864 / 421 / 320 |
| Pin | U4 | 12460 / 9262 / 6425 | 10319 / 8100 / 5356 | 81.1 / 108.0 / 155.7 | 65107 / 4417 / 52 | 1099 / 445 / 287 |
| Open | U1 | 51352 / 11507 / 6364 | 43937 / 9684 / 5402 | 26.3 / 98.0 / 156.3 | 32666 / 1996 / 13 | 2567 / 467 / 370 |
| Open | U4 | 52304 / 10581 / 6630 | 44320 / 9024 / 5592 | 27.0 / 107.8 / 151.4 | 34624 / 2571 / 24 | 2547 / 446 / 348 |

- At 32 clients the option improved CPU and throughput together in five
  of six U1 pairs on the pinned CPU, and in all six pairs for each of
  the other three configurations.
- Moving from 23 to 24 clients on pinned U1 increased median waits from
  zero to 1,389 per process. At 24 clients p99 improved but p99.9 went
  from 1.96 to 2.02 ms. The decision uses queue depth. Client count alone
  cannot predict whether it will trigger.
- Low concurrency remains a weakness. At one and eight clients no
  process requested a wait. With eight clients on the pinned CPU the
  two U1 arms still differed by 10% in median CPU. Interpret small
  differences carefully.
- The wide gap between open and pinned CPU costs is mostly system
  time. Context switches alone would suggest the opposite ranking.
  Whole-process guest steal was 0.085% in the [pinned](driver-options-pin.csv)
  and 0.56% in the [open](driver-options-open.csv) trials.

## Timer control

A separate [driver](timers.rs) runs the [same body](timer_body.rs)
under both imports. A barrier lets 32 clients connect before the caller
starts 150 consecutive deadlines spaced 2 ms apart on an absolute
schedule. We measure lateness on the calling thread. Once the last
timer fires, clients finish their current exchange. Every response and
server total is checked. The number of exchanges varies, so use these
runs for timer delays only. Each p99 is the second largest of 150
observations. The figures below are medians of those per-process p99s.

| Placement | Pool | Timer lateness p99 µs, off / on / Tokio |
| --- | --- | ---: |
| Pin | U1 | 519 / 845 / 546 |
| Pin | U4 | 663 / 786 / 492 |
| Open | U1 | 2332 / 1551 / 2330 |
| Open | U4 | 2150 / 1269 / 1578 |

Both pinned timer comparisons worsened with the option. Both open ones
improved at p99, although U1 median lateness went from 241 to 586 µs.
These include runtime and OS wake delays. Guest steal was 0.28% in
the [pinned](driver-timers-pin.csv) and 2.23% in the [open](driver-timers-open.csv)
timer runs.

## Tracing and selection

[Separate syscall replays](driver-calls.csv) for pinned U1 at 32 clients
showed 37,071 → 17,679 `epoll_wait` calls and 81 → 16,608 futex calls.
On open placement even the total traced syscall count rose. Tracing
can change both queue depth and wait frequency. Those counts describe
whole traced processes. The table above uses untraced timings only.
[Linked code](driver-native.csv) for this build has 143 instructions
in `Lane::push`, including three explicit locks and two memory exchanges.
That is 12 more instructions than [the previous comparison](../bursts/arrival-after-native.csv)
with the same counts of these synchronization sites. The programs also
differ in harness code, and static sites give no dynamic frequency.

Two earlier screens guided selection. Both used the same counts and
checksum and separate builds. The [initial patch](v1.patch) at
`232f9d0` triggered at eight tasks for one physical worker. At eight
clients pinned it **increased** CPU from 8,634 to 13,219 ns/job despite
many fewer switches. See [216 trials](initial.csv) and [medians](initial.md).
This early build predates the binary hash manifest. The [next patch](v2.patch)
at `e4a7b40` tested thresholds 16 and 24 against the unchanged base.
At 16 clients pinned, 16 still cost 5% more CPU. At 24 through 64 clients,
24 reduced pinned CPU in all four cells. See [288 trials](screen.csv),
[medians](screen.md) and [build hashes](screen.json). The threshold is
an empirical choice. The final 576-process comparison covers both pool
sizes and includes a fresh stock control.

## Replay

Python can verify the saved series without building anything.

```sh
python3 -B -W error -m unittest discover -s experiments/echo
python3 -B experiments/echo/confirm.py experiments/echo/driver.json --summary
```

For new runs use a full clone on Linux with Rust, Python 3, `taskset`,
`patch`, `strace` and `objdump`. Use fresh output stems. The first two
commands repeat the early screens. The remaining commands repeat the
builder and timer controls, then trace and disassemble separately.

```sh
python3 -B experiments/echo/echo.py initial --out target/old.csv
python3 -B experiments/echo/echo.py screen --out target/depth.csv
python3 -B experiments/echo/confirm.py target/new.json --build
for work in options timers; do
  for mask in pin open; do
    python3 -B experiments/echo/confirm.py target/new.json --run "$work" "$mask"
  done
done
python3 -B experiments/echo/confirm.py target/new.json --summary
python3 -B experiments/echo/confirm.py target/new.json --trace
objdump -d --demangle --no-show-raw-insn target/echo/new/target/release/examples/options \
  | python3 -B scripts/inspect_native.py
```
