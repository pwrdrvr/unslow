// Adapted from Tokio rt_backlog.rs at dea7a470b6.
// Copyright (c) Tokio Contributors. See ../../licenses/TOKIO-MIT.

use super::tokio;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::time::Duration;

use tokio::runtime::Builder;

#[test]
fn peer_drains_pending_fifo_while_owner_cannot_help() {
    for workers in [2, 4] {
        for driver in [false, true] {
            let mut builder = Builder::new_multi_thread();
            builder.worker_threads(workers);
            if driver {
                builder.enable_all();
            }
            let rt = builder.build().unwrap();
            let (tx, rx) = mpsc::channel();
            let (release, wait) = mpsc::channel();
            let owner = rt.spawn(async move {
                let mut pending = Vec::new();
                for id in 0..128 {
                    let tx = tx.clone();
                    pending.push(tokio::spawn(async move {
                        tx.send(id).unwrap();
                    }));
                }
                // Displace the last child from the private LIFO slot.
                let sentinel = tokio::spawn(async {});
                wait.recv_timeout(Duration::from_secs(10)).unwrap();
                sentinel.await.unwrap();
                for task in pending {
                    task.await.unwrap();
                }
            });
            // No further submissions to wake a worker. A forgotten lease
            // would leave the FIFO stranded until the owner timed out.
            let mut seen = [false; 128];
            for _ in 0..seen.len() {
                let id = rx.recv_timeout(Duration::from_secs(5)).unwrap();
                assert!(!std::mem::replace(&mut seen[id], true));
            }
            release.send(()).unwrap();
            rt.block_on(owner).unwrap();
        }
    }
}

#[test]
fn single_queued_child_reaches_a_peer_in_any_idle_state() {
    for workers in [2, 4] {
        let rt = Builder::new_multi_thread()
            .worker_threads(workers)
            .build()
            .unwrap();
        // Submitting the owner from outside wakes one worker and then a
        // second. The child is published while that second worker searches
        // or parks. A notification lost in that window strands the child.
        for round in 0..3_000 {
            let (ran, wait) = mpsc::channel();
            let owner = rt.spawn(async move {
                let child = tokio::spawn(async move {
                    ran.send(()).unwrap();
                });
                // Displace the child from the private LIFO slot.
                let sentinel = tokio::spawn(async {});
                wait.recv_timeout(Duration::from_secs(10))
                    .unwrap_or_else(|_| panic!("no peer ran the child in round {round}"));
                sentinel.await.unwrap();
                child.await.unwrap();
            });
            rt.block_on(owner).unwrap();
        }
    }
}

#[test]
fn yielded_tasks_reach_peers_while_the_owner_cannot_help() {
    let rt = Builder::new_multi_thread()
        .worker_threads(4)
        .build()
        .unwrap();
    for round in 0..1_000 {
        let (ran, wait) = mpsc::channel();
        let owner = rt.spawn(async move {
            let mut children = Vec::new();
            for _ in 0..3 {
                let ran = ran.clone();
                children.push(tokio::spawn(async move {
                    // Each yield pushes this task to the back of a run queue
                    // and notifies from whichever worker polled it.
                    tokio::task::yield_now().await;
                    tokio::task::yield_now().await;
                    // The last child runs after the owner stopped listening.
                    let _ = ran.send(());
                }));
            }
            // Two children sit in this worker's run queue and need a peer
            // from here on. The third stays in its private LIFO slot.
            for _ in 0..2 {
                wait.recv_timeout(Duration::from_secs(10))
                    .unwrap_or_else(|_| panic!("children stranded in round {round}"));
            }
            children
        });
        for child in rt.block_on(owner).unwrap() {
            rt.block_on(child).unwrap();
        }
    }
}

#[test]
fn cancellation_and_overflow_preserve_single_ownership() {
    struct Guard(Arc<[AtomicUsize]>, usize);
    impl Drop for Guard {
        fn drop(&mut self) {
            self.0[self.1].fetch_add(1, SeqCst);
        }
    }

    let rt = Builder::new_multi_thread()
        .worker_threads(4)
        .build()
        .unwrap();
    let expected = 4096usize;
    // A total alone could mask a duplicate in one slot and a missing drop in another.
    let dropped: Arc<[AtomicUsize]> = (0..expected).map(|_| AtomicUsize::new(0)).collect();
    let counter = dropped.clone();
    let owner = rt.spawn(async move {
        let mut jobs = Vec::new();
        for id in 0..expected {
            let guard = Guard(counter.clone(), id);
            let handle = tokio::spawn(async move {
                let _guard = guard;
                tokio::task::yield_now().await;
                id
            });
            if id.is_multiple_of(3) {
                handle.abort();
            }
            jobs.push(handle);
        }
        for (id, job) in jobs.into_iter().enumerate() {
            match job.await {
                Ok(result) => assert_eq!(id, result),
                Err(err) => assert!(id.is_multiple_of(3) && err.is_cancelled()),
            }
        }
    });
    rt.block_on(owner).unwrap();
    for (id, count) in dropped.iter().enumerate() {
        assert_eq!(count.load(SeqCst), 1, "drop count for job {id}");
    }
}
