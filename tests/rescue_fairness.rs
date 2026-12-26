use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::time::Duration;
use unslow::{Builder, block_on, spawn};

#[test]
fn a_stalled_owners_child_does_not_wait_for_all_newer_roots() {
    const LIMIT: Duration = Duration::from_secs(3);
    const ROOTS: usize = 1024;
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .queue_delay(LIMIT)
        .overload_threshold(usize::MAX)
        .build()
        .unwrap();

    // Hold the only possible rescuer while the other owner queues a child.
    let (entered, blocked) = mpsc::channel();
    let (rescue, parked) = mpsc::channel();
    let helper = rt.spawn(async move {
        entered.send(()).unwrap();
        parked.recv_timeout(2 * LIMIT).unwrap();
    });
    blocked.recv_timeout(LIMIT).unwrap();
    let newer = Arc::new(AtomicUsize::new(0));
    let seen = newer.clone();
    let (queued, ready) = mpsc::channel();
    let (ran, child) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let parent = rt.spawn(async move {
        drop(spawn(async move {
            ran.send(seen.load(SeqCst)).unwrap();
        }));
        queued.send(()).unwrap();
        hold.recv_timeout(3 * LIMIT).unwrap();
    });
    ready.recv_timeout(LIMIT).unwrap();

    // Every second external submission lands behind the parent. Keep
    // enough newer roots there to cover several capped rescue batches.
    for _ in 0..ROOTS {
        drop(rt.spawn(async {}));
        let count = newer.clone();
        drop(rt.spawn(async move {
            count.fetch_add(1, SeqCst);
        }));
    }
    rescue.send(()).unwrap();
    let overtook = child.recv_timeout(LIMIT);
    release.send(()).unwrap();
    block_on(helper).unwrap();
    block_on(parent).unwrap();
    assert!(overtook.unwrap() < ROOTS, "every newer root ran first");
}
