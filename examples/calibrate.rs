//! Process accounting controls. Context switches and kernel entries differ.
//! Run in release mode with no other workloads on the host.
#[path = "shared/usage.rs"]
mod usage;

use std::hint::black_box;
use std::time::{Duration, Instant};
use unslow::Builder;
use usage::Usage;

const N: usize = 200_000;

fn measure(name: &str, iterations: usize, run: impl FnOnce() -> usize) {
    let before = Usage::now();
    let start = Instant::now();
    let result = run();
    let wall_ns = start.elapsed().as_nanos();
    let d = Usage::now().since(before);
    assert_eq!(result, iterations);
    let optional = |value: Option<u32>| value.map(|v| v.to_string()).unwrap_or_default();
    println!(
        "{name},{iterations},{wall_ns},{},{},{},{},{},{},{}",
        d.user_us,
        d.sys_us,
        d.switches,
        d.voluntary,
        d.involuntary,
        optional(d.mach_calls),
        optional(d.unix_calls)
    );
}

fn main() -> std::io::Result<()> {
    println!(
        "case,iterations,wall_ns,user_us,sys_us,switches,voluntary,involuntary,mach_calls,unix_calls"
    );
    measure("control", N, || {
        for i in 0..N {
            black_box(i);
        }
        N
    });
    measure("os_yield", N, || {
        for _ in 0..N {
            std::thread::yield_now();
        }
        N
    });
    {
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .build()?;
        rt.block_on(rt.spawn(async {})).unwrap();
        measure("tokio_yield", N, || {
            rt.block_on(rt.spawn(async {
                for _ in 0..N {
                    tokio::task::yield_now().await;
                }
                N
            }))
            .unwrap()
        });
    }
    for factor in [1, 4] {
        let rt = Builder::new_multi_thread()
            .cpu_budget(1)
            .threads_per_cpu(factor)
            .build()?;
        rt.block_on(rt.spawn(async {})).unwrap();
        measure(&format!("unslow{factor}_yield"), N, || {
            rt.block_on(rt.spawn(async {
                for _ in 0..N {
                    unslow::yield_now().await;
                }
                N
            }))
            .unwrap()
        });
    }
    // Use the same quiet interval for all pools. Count process CPU including
    // the calling thread, all workers and any coordinator.
    let idle = || {
        std::thread::sleep(Duration::from_millis(500));
        0
    };
    {
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(8)
            .build()?;
        rt.block_on(rt.spawn(async {})).unwrap();
        std::thread::sleep(Duration::from_millis(50));
        measure("tokio_idle_8", 0, idle);
    }
    for factor in [1, 4] {
        let rt = Builder::new_multi_thread()
            .cpu_budget(8)
            .threads_per_cpu(factor)
            .build()?;
        rt.block_on(rt.spawn(async {})).unwrap();
        std::thread::sleep(Duration::from_millis(50));
        let before = rt.metrics();
        measure(&format!("unslow{factor}_idle_8"), 0, idle);
        let after = rt.metrics();
        assert_eq!(before.polls, after.polls);
        assert_eq!(before.coordinator_checks, after.coordinator_checks);
        assert_eq!(after.queued + after.in_poll, 0);
    }
    Ok(())
}
