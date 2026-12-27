//! One chain per owner. Hold job count, response checks and result fold fixed.
#[path = "shared/usage.rs"]
mod usage;

use std::time::Instant;
use unslow::{Builder, Metrics, spawn};
use usage::Usage;

const WORK: usize = 131072;

async fn produce(id: usize, n: usize, stride: usize, metrics: Metrics) -> (usize, u64, Vec<u64>) {
    let mut latencies = Vec::with_capacity(WORK / n);
    let mut sum = 0_u64;
    let mut reads = 0;
    for j in 0..WORK / n {
        let start = Instant::now();
        if stride != 0 && j.is_multiple_of(stride) {
            // At least this parent is live. Each lane can report
            // at most n children and each parent has a fixed home. A
            // producer can change owners between these lane samples.
            let live = metrics.num_alive_tasks();
            assert!((1..=n + n * n).contains(&live));
            reads += 1;
        }
        let expected = id * (WORK / n) + j;
        let value = spawn(async move { expected }).await.unwrap();
        assert_eq!(value, expected);
        sum += value as u64;
        latencies.push(start.elapsed().as_nanos() as u64);
    }
    (reads, sum, latencies)
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    let n: usize = args[1].parse().unwrap();
    let stride: usize = args[2].parse().unwrap();
    assert!(matches!(n, 1 | 4 | 8) && matches!(stride, 0 | 1 | 128));
    let rt = Builder::new_multi_thread()
        .worker_threads(n)
        .cpu_budget(n)
        .build()
        .unwrap();
    let view = rt.metrics();
    let usage = Usage::now();
    let started = Instant::now();
    let parents: Vec<_> = (0..n)
        .map(|id| rt.spawn(produce(id, n, stride, view.clone())))
        .collect();
    let answers = rt.block_on(async move {
        let mut results = Vec::with_capacity(n);
        for parent in parents {
            results.push(parent.await.unwrap());
        }
        results
    });
    let wall = started.elapsed().as_nanos();
    let usage = Usage::now().since(usage);
    let _platform = (usage.mach_calls, usage.unix_calls);
    let reads = answers.iter().map(|v| v.0).sum::<usize>();
    let sum = answers.iter().map(|v| v.1).sum::<u64>();
    assert_eq!(sum, WORK as u64 * (WORK as u64 - 1) / 2);
    assert_eq!(reads, WORK.checked_div(stride).unwrap_or_default());
    assert_eq!(view.num_alive_tasks(), 0);
    assert_eq!(view.spawned_tasks_count(), (WORK + n) as u64);
    let mut ns: Vec<u64> = answers.into_iter().flat_map(|v| v.2).collect();
    assert_eq!(ns.len(), WORK);
    ns.sort_unstable();
    let q = |p: usize| ns[(p * WORK).div_ceil(1000) - 1];
    let m = rt.metrics();
    println!(
        "{n},{stride},{WORK},{reads},{sum},{wall},{},{},{},{},{},{},{},{},{},{},{}",
        usage.user_us,
        usage.sys_us,
        usage.switches,
        usage.voluntary,
        usage.involuntary,
        q(500),
        q(990),
        q(999),
        ns[WORK - 1],
        m.moves(),
        m.polls
    );
}
