// Adapted from Tokio rt_metrics.rs at dea7a470b6.
// Copyright (c) Tokio Contributors. See ../../licenses/TOKIO-MIT.

use super::tokio;
use std::time::Duration;

#[test]
fn task_counts_across_shards() {
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .build()
        .unwrap();
    let handle = rt.handle().clone();
    let mut pending = Vec::new();
    // Multiple wraps of the task-to-shard mapping, with live tasks in
    // several generations. No task can finish before its sender is dropped.
    for round in 1..=4 {
        for _ in 0..128 {
            let (tx, rx) = tokio::sync::oneshot::channel::<()>();
            pending.push((tx, rt.spawn(rx)));
        }
        assert_eq!(super::live(&handle), pending.len());
        for i in 0..96 {
            let (tx, job) = pending.swap_remove((round as usize + 17 * i) % pending.len());
            if i % 2 == 0 {
                job.abort();
                assert!(rt.block_on(job).unwrap_err().is_cancelled());
            } else {
                tx.send(()).unwrap();
                rt.block_on(job).unwrap().unwrap();
            }
        }
        // The join waker may run before removal finishes.
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while super::live(&handle) != pending.len() {
            assert!(std::time::Instant::now() < deadline);
            std::thread::yield_now();
        }
    }
    drop(rt);
    assert_eq!(super::live(&handle), 0);
}
