#![cfg(feature = "tokio")]
use std::sync::{
    Arc,
    atomic::{AtomicUsize, Ordering},
};
use unslow::{Builder, yield_now};

#[test]
fn independent_yields_get_a_bounded_first_turn() {
    for interval in [None, Some(1), Some(6)] {
        for tasks in [1, 24, 128] {
            let mut b = Builder::new_current_thread();
            if let Some(n) = interval {
                b.event_interval(n);
            }
            let rt = b.enable_all().build().unwrap();
            let started = Arc::new(AtomicUsize::new(0));
            let mut handles = Vec::new();
            for _ in 0..tasks {
                let counter = started.clone();
                handles.push(rt.spawn(async move {
                    counter.fetch_add(1, Ordering::Relaxed);
                    yield_now().await;
                    1
                }));
            }
            rt.block_on(yield_now());
            assert_eq!(
                started.load(Ordering::Relaxed),
                tasks.min(interval.unwrap_or(61) as usize)
            );
            assert_eq!(rt.metrics().queued, tasks);
            assert!(handles.iter().all(|h| !h.is_finished()));
            let total = rt.block_on(async {
                let mut acc = 0;
                for task in handles {
                    acc += task.await.unwrap();
                }
                acc
            });
            assert_eq!(total, tasks);
        }
    }
}

#[test]
fn arrivals_in_the_middle_cannot_extend_a_deferred_turn() {
    use std::sync::atomic::AtomicBool;
    let rt = Builder::new_current_thread().enable_all().build().unwrap();
    // One task defers with exactly one existing sibling. The sibling adds
    // a large batch whose callbacks must not run before control returns.
    let later = Arc::new(AtomicBool::new(false));
    let started = later.clone();
    let first = rt.spawn(async { yield_now().await });
    let second = rt.spawn(async move {
        for _ in 0..1000 {
            let x = started.clone();
            drop(unslow::spawn(async move {
                x.store(true, Ordering::Release);
            }));
        }
    });
    rt.block_on(yield_now());
    assert!(second.is_finished());
    assert!(!first.is_finished());
    assert!(!later.load(Ordering::Acquire));
    rt.block_on(first).unwrap();
    rt.block_on(second).unwrap();
}
