use rayon::prelude::*;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, mpsc};
use std::thread;
use std::time::Duration;
use unslow_regression::cpu::{CpuLanes, Placement};
use unslow_regression::{locality, stock};

const LIMIT: Duration = Duration::from_secs(5);

#[test]
fn nested_joins_can_borrow_without_escaping_the_request() {
    for policy in [
        Placement::Shared,
        Placement::Home { width: 1 },
        Placement::Home { width: 2 },
        Placement::Spare { width: 1 },
    ] {
        let cpu = Arc::new(CpuLanes::new(4, policy).unwrap());
        let count = Arc::new(AtomicUsize::new(0));
        let rt = locality(2, 4);
        let mut handles = Vec::new();
        for stream in 0..128u32 {
            let cpu = cpu.clone();
            let count = count.clone();
            handles.push(rt.spawn(async move {
                cpu.call(stream as usize, move || {
                    let mut words = [stream; 32];
                    let (a, b) = words.split_at_mut(16);
                    rayon::join(|| a.fill(stream + 1), || b.fill(stream + 2));
                    let mut total = 0;
                    rayon::scope(|scope| {
                        scope.spawn(|_| total = words.par_iter().sum::<u32>());
                    });
                    count.fetch_add(1, Relaxed);
                    (total, rayon::current_num_threads())
                })
                .await
            }));
        }
        for (stream, handle) in handles.into_iter().enumerate() {
            let (total, width) = rt.block_on(handle).unwrap();
            assert_eq!(total, stream as u32 * 32 + 48);
            assert_eq!(
                width,
                match policy {
                    Placement::Shared => 4,
                    Placement::Home { width } | Placement::Spare { width } => width,
                }
            );
        }
        assert_eq!(count.load(Relaxed), 128);
    }
}

#[test]
fn independent_work_progresses_behind_a_blocked_lane() {
    let rt = locality(1, 1);
    let lanes = Arc::new(CpuLanes::new(2, Placement::Spare { width: 1 }).unwrap());
    let (release, blocked) = mpsc::channel();
    let (ready, started) = mpsc::channel();
    let cpu = lanes.clone();
    let task = rt.spawn(async move {
        cpu.call(7, move || {
            ready.send(thread::current().id()).unwrap();
            blocked.recv_timeout(LIMIT).unwrap();
        })
        .await;
    });
    let owner = started.recv_timeout(LIMIT).unwrap();
    let helper = rt.block_on(lanes.call(7, move || {
        release.send(()).unwrap();
        thread::current().id()
    }));
    assert_ne!(owner, helper);
    rt.block_on(task).unwrap();
    assert_eq!(owner, rt.block_on(lanes.call(7, || thread::current().id())));
}

#[test]
fn same_pool_works_with_both_executors_and_propagates_panics() {
    let lanes = Arc::new(CpuLanes::new(2, Placement::Home { width: 1 }).unwrap());
    let a = stock(1);
    let b = locality(1, 1);
    let first = a.block_on(lanes.call(3, || thread::current().id()));
    let other = b.block_on(lanes.call(2, || thread::current().id()));
    assert_ne!(first, other);
    let cpu = lanes.clone();
    let failed = b.spawn(async move { cpu.call(3, || panic!("user callback")).await });
    assert!(b.block_on(failed).unwrap_err().is_panic());
    assert_eq!(b.block_on(lanes.call(3, || thread::current().id())), first);
}

#[test]
fn dropping_a_queued_call_skips_work_without_stranding_followups() {
    use std::future::Future;
    use std::task::{Context, Waker};
    let cpu = Arc::new(CpuLanes::new(1, Placement::Home { width: 1 }).unwrap());
    let (ready, started) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let other = cpu.clone();
    let rt = stock(1);
    let job = rt.spawn(async move {
        other
            .call(0, move || {
                ready.send(()).unwrap();
                wait.recv_timeout(LIMIT).unwrap();
            })
            .await;
    });
    started.recv_timeout(LIMIT).unwrap();
    let counter = Arc::new(AtomicUsize::new(0));
    let clone = counter.clone();
    let mut queued = Box::pin(cpu.call(0, move || clone.fetch_add(1, Relaxed)));
    assert!(
        queued
            .as_mut()
            .poll(&mut Context::from_waker(Waker::noop()))
            .is_pending()
    );
    drop(queued);
    release.send(()).unwrap();
    rt.block_on(job).unwrap();
    assert_eq!(rt.block_on(cpu.call(0, || 42)), 42);
    assert_eq!(counter.load(Relaxed), 0);
}
