//! Verify where progress comes from before any held poll can return.
use std::future::Future;
use std::pin::Pin;
use std::sync::mpsc;
use std::time::Duration;
use unslow::{Builder, spawn, worker_id};

// Hold each ancestor in its first poll. No async suspension, blocking-pool
// handoff or timer permits its child to run. A timeout is a test failure.
fn descend(holds: usize) -> Pin<Box<dyn Future<Output = Vec<usize>> + Send>> {
    Box::pin(async move {
        let here = worker_id().unwrap();
        let mut path = vec![here];
        if holds != 0 {
            let (signal, arrival) = mpsc::channel();
            let child = spawn(async move {
                let path = descend(holds - 1).await;
                signal.send(()).unwrap();
                path
            });
            arrival
                .recv_timeout(Duration::from_secs(3))
                .expect("a child must progress before its parent can return");
            path.extend(child.await.unwrap());
        }
        path
    })
}

fn check(workers: usize, percent: usize, owners: usize, target: usize, holds: usize) {
    let rt = Builder::new_multi_thread()
        .cpu_budget(4)
        .worker_threads(workers)
        .busy_target(percent)
        .build()
        .unwrap();
    assert_eq!(rt.metrics().owners, owners);
    let path = rt.block_on(async {
        for id in 0..target {
            assert_eq!(spawn(async { worker_id() }).await.unwrap(), Some(id));
        }
        spawn(descend(holds)).await.unwrap()
    });
    assert_eq!(path.len(), holds + 1);
    let local = (workers - target).div_ceil(owners);
    for (i, worker) in path.iter().copied().enumerate() {
        assert!(worker < workers && !path[..i].contains(&worker));
        if i < local {
            assert_eq!(worker % owners, target, "{path:?}");
        } else {
            assert_ne!(worker % owners, target, "{path:?}");
        }
    }
}

#[test]
fn surplus_workers_cover_the_low_numbered_owners_first() {
    for workers in 4..=8 {
        for target in 0..4 {
            check(workers, 100, 4, target, 1);
        }
    }
}

#[test]
fn deeper_blocking_uses_up_one_local_worker_per_level() {
    for factor in 1..=4 {
        for target in [0, 3] {
            check(factor * 4, 100, 4, target, factor.min(3));
        }
    }
    // With a 25% target, ten workers have three owners. Only owner zero
    // has a fourth worker for the leaf behind three stalled ancestors.
    for target in 0..3 {
        check(10, 25, 3, target, 3);
    }
}
