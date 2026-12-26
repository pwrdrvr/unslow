# Kernel and machine-code checks

## Calibrating the counters

The scheduler uses async suspension for `yield_now`. The calibration example
separately measures an OS thread yield. On an M2 Max at `39899a5` the
[200,000 OS yields](m2-39899a5.csv) produced 200,001 Mach calls but only
65 context switches. In the same run Tokio's async yields recorded 1 Mach
call and 11 switches. U1 recorded 3 and 3, U4 recorded 3 and 25. The small
constant counts include measurement activity. Darwin counts come from
`TASK_EVENTS_INFO`. A switch count cannot recover the number of kernel calls.

The [M2 repeat at 3a56fa5](../measurements/m2/calibrate.csv) again recorded
200,001 Mach calls for the OS loop, this time with 138 switches. Async
yields produced 1, 3 and 3 Mach calls for Tokio, U1 and U4. The 32-worker
idle check charged 26 µs of process CPU over 503 ms.

A [Linux run](linux-calibration.csv) of the same control recorded two context
switches for the OS loop. A [separate traced replay](linux-yields.txt)
recorded exactly 200,000 `sched_yield` calls for that process. The three
native Linux controls at `3a56fa5` recorded 1, 3 and 3 switches for that loop
on Intel, AMD and Graviton respectively. Over a separate 500 ms idle interval
the eight-owner, 32-worker pool charged 42, 36 and 10 µs of process CPU,
including the caller's measurement overhead. This short idle check cannot establish power use.

## Syscalls and timing

[Linux timings](timing-2d106fe.csv) and [strace counts](trace-2d106fe.csv)
come from separate processes at `2d106fe` on an eight-vCPU AMD sandbox. The
trace replays the first occurrence of each selected argument vector. It
validates job counts and checksums. It includes pool startup, warmup,
verification and teardown. Timing rows exclude these phases. The guest's
steal time was unavailable in this earlier series. Do not compare its absolute
speed with the native runs.

| Case | CPUs | Call | Tokio | U1 | U4 |
| --- | ---: | --- | ---: | ---: | ---: |
| chain | 1 | futex | 31 | 13 | 235 |
| chain | 8 | futex | 456 | 215 | 329 |
| inject | 1 | futex | 8,522 | 7,075 | 12,144 |
| inject | 8 | futex | 13,442 | 105,908 | 98,488 |
| echo | 1 | epoll_wait | 1,238 | 36,929 | 36,823 |
| echo | 8 | epoll_wait | 1,615 | 11,118 | 10,815 |

None of the 30 traced comparisons issued `sched_yield`. The socket and
injection rows point to wake frequency and reactor traffic as useful places
to investigate. Tracing can alter the number of wakes and the timing of
inbox swaps. An uncontended mutex can operate entirely in user space.
`clock_gettime` may use a vDSO. Use the untraced CPU and wall columns to
evaluate changes.

```sh
cargo build --locked --release --features tokio --example compare --example calibrate
python3 -B scripts/bench.py --profiles chain fanout yield inject echo --cpus 1 8 --repeat 6 --out target/timing.csv
python3 -B scripts/inspect_linux.py trace target/timing.csv > target/calls.csv
strace -f -c -e sched_yield,futex target/release/examples/calibrate
```

## Linked machine code

At `3a56fa5` all three hosts timed the ordinary release build. Each host
also compiled a separate `target-cpu=native` build **after** the timings.
The static counts come from the linked executable. Only the generic builds
were timed. The historical parser selected five monomorphizations of
`Runnable::run` and nine scheduler bodies on each host. These counts include
unwind paths. An instruction site may execute zero, one or many times.

| Build | Matched instructions | Explicit lock | Memory xchg | Outlined atomic refs | Inline LSE |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Intel generic](../measurements/intel/generic.csv) | 2,939 | 70 | 14 | 0 | 0 |
| [Intel native](../measurements/intel/native.csv) | 2,939 | 70 | 14 | 0 | 0 |
| [AMD generic](../measurements/amd/generic.csv) | 2,939 | 70 | 14 | 0 | 0 |
| [AMD native](../measurements/amd/native.csv) | 2,941 | 70 | 14 | 0 | 0 |
| [Graviton generic](../measurements/graviton/generic.csv) | 2,972 | 0 | 0 | 86 | 0 |
| [Graviton native](../measurements/graviton/native.csv) | 2,948 | 0 | 0 | 0 | 87 |

The [Apple M2 Max binary](../measurements/m2/generic.csv) at the same source
revision used the corrected parser. Fourteen bodies contained 2,841
instructions, 65 inline LSE sites and no exclusive or named outlined atomic
branches. The sole direct clock call was in `Core::offer`. The macOS build
used a different OS target and compiler from the Linux builds.

The x86 generic CSVs are identical. Eleven body lengths changed on each
native build despite the unchanged lock totals. Both
[Intel](../measurements/intel/highlights.txt) and
[AMD](../measurements/amd/highlights.txt) show `lock cmpxchg` at offset
`0x38` for the lane mutex and a memory `xchg` on release. The counter
increment in `Lane::retire` precedes the sentinel-key return. It is
incorrect to attribute every atomic to `Arc` or to claim every retirement
takes a queue lock.

The [Arm excerpt](../measurements/graviton/highlights.txt) shows generic
calls to named compare-and-swap, exchange and add helpers. The native build
uses inline LSE instructions. The excerpt filter omitted some compare-and-swap
forms. It covers a subset of the sites in the CSV. The old `exclusive`
column also counted ordinary acquire loads and release stores and must be
ignored. The current parser distinguishes exclusive instructions, named
branches and other symbol references. Retain disassembly for new runs when
verifying instruction selection. No architecture-specific speedup follows
from a static count.

Run from the measured source tree, keeping the new parser in `$PARSER`.
Use GNU objdump or LLVM's equivalent with instruction bytes hidden.

```sh
cargo build --locked --release --features tokio --example compare
objdump -Cd --no-show-raw-insn target/release/examples/compare > target/generic.s
python3 -B "$PARSER" < target/generic.s > target/generic.csv
CARGO_TARGET_DIR=target/local RUSTFLAGS="-Ctarget-cpu=native" cargo build --locked --release --features tokio --example compare
objdump -Cd --no-show-raw-insn target/local/release/examples/compare > target/native.s
python3 -B "$PARSER" < target/native.s > target/native.csv
```
