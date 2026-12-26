//! Measure an adversarial synchronous wait *inside* a parent poll.
//! A 20ms fuse always releases the parent, even with no runnable peer.
#[path = "shared/usage.rs"]
mod usage;

use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};
use unslow::Metrics;
use usage::Usage;

const LIMIT: Duration = Duration::from_millis(20);

macro_rules! workload {
    ($runtime:ident) => {
        pub(super) async fn run(rounds: usize) -> Vec<(bool, bool, u64)> {
            let mut results = Vec::with_capacity(rounds);
            for _ in 0..rounds {
                let parent = $runtime::spawn(async {
                    let origin = thread::current().id();
                    let (send, receive) = mpsc::sync_channel(1);
                    let start = Instant::now();
                    let child = $runtime::spawn(async move {
                        let delay = start.elapsed().as_nanos() as u64;
                        let moved = thread::current().id() != origin;
                        let _ = send.send(());
                        (moved, delay)
                    });
                    // Only the child can release this poll before the fuse.
                    let progress = receive.recv_timeout(LIMIT).is_ok();
                    let (moved, delay) = child.await.unwrap();
                    assert!(!progress || moved);
                    (progress, moved, delay)
                });
                results.push(parent.await.unwrap());
            }
            results
        }
    };
}
mod stock {
    use super::*;
    workload!(tokio);
}
mod local {
    use super::*;
    workload!(unslow);
}

fn measure(
    engine: &str,
    budget: usize,
    workers: usize,
    rounds: usize,
    run: impl Fn(usize) -> Vec<(bool, bool, u64)>,
    metrics: impl Fn() -> Option<Metrics>,
) {
    run(2);
    let before = metrics();
    let start = Usage::now();
    let rows = run(rounds);
    let used = Usage::now().since(start);
    let after = metrics();
    assert_eq!(rows.len(), rounds);
    let progress = rows.iter().filter(|r| r.0).count();
    let changed = rows.iter().filter(|r| r.1).count();
    if workers == 1 {
        assert_eq!((progress, changed), (0, 0));
    }
    let mut times: Vec<_> = rows.iter().map(|r| r.2).collect();
    times.sort_unstable();
    let p = |percent: usize| times[(percent * rounds).div_ceil(100) - 1];
    let delta = |f: fn(&Metrics) -> u64| match (&before, &after) {
        (Some(a), Some(b)) => (f(b) - f(a)).to_string(),
        _ => String::new(),
    };
    let opt = |x: Option<u32>| x.map(|n| n.to_string()).unwrap_or_default();
    println!(
        "{engine},{budget},{workers},{rounds},{},{progress},{changed},{},{},{},{},{},{},{},{},{},{},{},{},{}",
        LIMIT.as_millis(),
        p(50),
        p(95),
        p(99),
        p(100),
        delta(Metrics::moves),
        delta(|m| m.handoffs),
        delta(|m| m.batches),
        delta(|m| m.coordinator_checks),
        used.user_us,
        used.sys_us,
        used.switches,
        opt(used.mach_calls),
        opt(used.unix_calls)
    );
}

fn main() -> std::io::Result<()> {
    let rounds: usize = std::env::args().nth(1).map_or(100, |n| n.parse().unwrap());
    assert!(rounds > 0);
    println!(
        "engine,budget,workers,rounds,fuse_ms,before_fuse,different_worker,p50_ns,p95_ns,p99_ns,max_ns,moves,handoffs,batches,checks,user_us,sys_us,switches,mach_calls,unix_calls"
    );
    for budget in [1, 2, 4, 8] {
        let n = if budget == 1 { rounds.min(5) } else { rounds };
        {
            let rt = tokio::runtime::Builder::new_multi_thread()
                .worker_threads(budget)
                .build()?;
            measure(
                "tokio",
                budget,
                budget,
                n,
                |r| rt.block_on(stock::run(r)),
                || None,
            );
        }
        for (engine, factor) in [("unslow1", 1), ("unslow4", 4)] {
            let rt = unslow::Builder::new_multi_thread()
                .cpu_budget(budget)
                .threads_per_cpu(factor)
                .build()?;
            measure(
                engine,
                budget,
                factor * budget,
                if factor == 1 { n } else { rounds },
                |r| rt.block_on(local::run(r)),
                || Some(rt.metrics()),
            );
        }
    }
    Ok(())
}
