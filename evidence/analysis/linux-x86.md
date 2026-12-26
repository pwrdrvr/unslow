# Linux scheduler baseline at `0ca8cab`

One small Boat VM running Ubuntu, 2 vCPUs reported as AMD EPYC 9355P.
Rust 1.97.1 (8bab26f4f), LLVM 22.1.6. Only the default release build of
[`compare`](../../examples/compare.rs) ran. The Intel Sapphire Rapids and AMD
Zen 4 settings below are compiler targets. There was no Intel timing run.

## Where the costs differ

[Timing medians](../initial/linux.csv) come from three fresh processes per
configuration in rotating order, at a budget of two owners. CPU is process
user plus system time per measured job. [Syscalls](../initial/linux-calls.csv)
come from **one separate whole-process trace** per configuration, including
startup, 1/8 warmup, verification and teardown. Each triplet lists **Tokio /
Unslow with 2 workers / Unslow with 8 workers**. Both Unslow pools have two
normal drivers.

| Profile | Jobs | CPU ns/job | p99 µs | Context switches | Traced futex calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| chain | 262144 | 789.5 / 843.3 / 839.9 | 22.01 / 27.92 / 24.49 | 47 / 801 / 780 | 88 / 149 / 172 |
| fanout | 262144 | 480.6 / 450.6 / 477.4 | 150.81 / 144.26 / 215.59 | 29 / 426 / 424 | 345 / 166 / 485 |
| yield | 524288 | 218.2 / 213.5 / 224.7 | 8.59 / 11.58 / 11.51 | 41 / 434 / 448 | 37 / 138 / 372 |
| inject | 131072 | 555.0 / 648.9 / 653.9 | 40.17 / 90.30 / 78.39 | 4246 / 7013 / 7532 | 6265 / 189505 / 192298 |

- **External injection** has the largest gap. CPU rose 17–18% and p99 roughly
  doubled against Tokio. Traces show about 30 times as many futex calls.
  Tracing can change how often queues drain and workers park. A futex call
  can return without sleeping. These totals cannot identify a particular
  lock or quantify the untraced cost.
- The [inject client](../../examples/shared/work.rs) runs on the calling
  thread, spawning in windows of 128. [`Core::submit`](../../src/scheduler.rs)
  selects a lane by atomic round robin and locks its queue to register,
  timestamp and publish work. Workers also need that lock to dequeue and
  retire tasks. A transition from inactive to active signals the lane's
  driver. The caller can also park waiting for a join. Distinguishing
  contention from repeated activation is a useful next measurement.
- **Chain** creates 524,320 tasks (32 clients plus two per job), yet both
  Unslow traces have fewer than 200 futex calls. Uncontended synchronization
  and reference counting still execute in user space. **Fanout** with two
  workers used 6% less CPU per job than Tokio, but the eight-worker pool had
  43% higher p99 than Tokio. For **yield**, all traces recorded zero
  `sched_yield` calls. Unslow's [yield](../../src/task.rs) wakes the task
  and returns Pending so the worker requeues it.

## What the compiler emitted

The [assembly counts](../initial/linux-assembly.csv) agree across both
targets for five matched library functions and five `Runnable::run`
specializations. The two historical rows labelled `Core::new` actually
describe the drop glue for a closure inside that function. I excluded
them from the comparison and corrected the reader to ignore those wrappers.
These are static sites in named bodies, including slow
paths and unwinding. Inlining can remove a name or fold other work into it.
Equal counts do not establish equal machine code or execution cost.

- In the Zen 4 output, `Lane::push` and `Lane::retire` both acquire the queue
  mutex with `lock cmpxchgl` at offset 56 and release with memory `xchgl`
  (implicitly locked). Both have paths to `Mutex::lock_contended` and
  `Mutex::wake`. The offset is specific to this build.
- `Lane::push` contains four explicit lock prefixes (one compare-exchange
  and three decrement sites) and two memory exchanges across its branches.
  It calls `Instant::now` while holding the queue lock. No trace recorded a
  `clock_gettime` syscall, consistent with a user-space clock read. This is
  the requeue path. Initial submissions call `Queue::push` directly.
- `Lane::retire` has one compare-exchange, one locked decrement and one
  memory exchange. Removing the live registry entry drops its task reference
  inside the critical section. The five task poll bodies range from 8 to
  22 explicit lock prefixes. Their generic future code differs.

There is no evidence here for choosing a CPU-specific release flag. A queue
change should preserve the single designated driver, publication before
notification, retention of live tasks through completion, and the
wake-during-poll protocol. Recheck injection and the local profiles together.

## Reproduce on x86-64 Linux

Use a clean checkout with the baseline Rust sources and lockfile, the
[inspection script](../../scripts/inspect_linux.py), Python 3 and `strace`.
Run timing and tracing first. The subsequent `cargo rustc` commands can
replace the example executable. Rebuild with the first Cargo command before
running it again. Each inspection applies the CPU flag to just the final
crate. Dependencies retain their normal target settings.

```sh
set -e
cargo build --locked --release --features tokio --example compare
python3 scripts/bench.py --profiles chain fanout yield inject --cpus 2 \
  --repeat 3 --out target/timing.csv
python3 scripts/inspect_linux.py trace target/timing.csv > target/calls.csv

mkdir -p target/inspect
for cpu in sapphirerapids znver4; do
  cargo rustc --locked --release --features tokio --lib -- \
    -Ctarget-cpu="$cpu" --emit=asm="target/inspect/$cpu-lib.s"
  cargo rustc --locked --release --features tokio --example compare -- \
    -Ctarget-cpu="$cpu" --emit=asm="target/inspect/$cpu-compare.s"
done
python3 scripts/inspect_linux.py asm target/inspect/*.s > target/assembly.csv
```

The binary checks every job against its sequential oracle. The timing
harness checks matching checksums and pool sizes, and the trace replay
checks the same arguments, pool sizes and checksum. The assembly reader
expects rustc's default x86 AT&T syntax and Rust symbol names. It reports
explicit lock prefixes, memory exchanges, 32/64-bit integer division and call sites
(excluding tail jumps). Use the symbol column to inspect each body locally.
