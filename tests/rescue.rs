//! Keep the original polls blocked until a child actually runs elsewhere.
//! The timeouts are failure bounds, not part of the schedule.

use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Arc, mpsc};
use std::time::Duration;
use unslow::{Builder, block_on, spawn, worker_id, yield_now};

const LIMIT: Duration = Duration::from_secs(3);

fn block_with_child(ran: mpsc::Sender<(usize, usize)>, hold: mpsc::Receiver<()>) {
    let owner = worker_id().unwrap();
    drop(spawn(async move {
        let _ = ran.send((owner, worker_id().unwrap()));
    }));
    hold.recv_timeout(2 * LIMIT).unwrap();
}

async fn churn(stop: Arc<AtomicBool>) {
    while !stop.load(Relaxed) {
        yield_now().await;
    }
}

#[test]
fn a_progressing_owner_can_rescue_even_under_pressure() {
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .overload_threshold(2)
        .build()
        .unwrap();
    let (busy, ready) = mpsc::channel();
    let (ran, child) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let parent = rt.spawn(async move {
        // Start blocking before the other lane fills so it cannot split to us.
        ready.recv_timeout(2 * LIMIT).unwrap();
        block_with_child(ran, hold);
    });

    // Even with one of these tasks in poll, two others remain queued. This
    // owner can run more work, but will never be idle or below the threshold.
    let stop = Arc::new(AtomicBool::new(false));
    let flag = stop.clone();
    let busy_owner = rt.spawn(async move {
        let one = spawn(churn(flag.clone()));
        let two = spawn(churn(flag.clone()));
        busy.send(()).unwrap();
        churn(flag).await;
        one.await.unwrap();
        two.await.unwrap();
    });

    let result = child.recv_timeout(LIMIT);
    let snapshot = rt.metrics();
    stop.store(true, Relaxed);
    release.send(()).unwrap();
    let (from, to) = result.unwrap_or_else(|e| panic!("child stranded: {e}, {snapshot:?}"));
    assert_ne!(from, to);
    block_on(parent).unwrap();
    block_on(busy_owner).unwrap();
}

#[test]
fn a_spare_on_another_stalled_owner_can_rescue() {
    // Owner 0 has workers 0 and 2, owner 1 only has worker 1. Occupy the
    // first driver without queueing anything that would trigger a takeover.
    let rt = Builder::new_multi_thread()
        .worker_threads(3)
        .cpu_budget(2)
        .build()
        .unwrap();
    let (entered, started) = mpsc::channel();
    let (release_first, hold_first) = mpsc::channel();
    let first = rt.spawn(async move {
        entered.send(worker_id().unwrap()).unwrap();
        hold_first.recv_timeout(3 * LIMIT).unwrap();
    });
    let first_driver = started.recv_timeout(LIMIT).unwrap();

    let (ran, child) = mpsc::channel();
    let (release_second, hold_second) = mpsc::channel();
    let second = rt.spawn(async move { block_with_child(ran, hold_second) });
    let result = child.recv_timeout(LIMIT);
    let snapshot = rt.metrics();
    release_first.send(()).unwrap();
    release_second.send(()).unwrap();
    let (second_driver, rescuer) =
        result.unwrap_or_else(|e| panic!("unused reserve: {e}, {snapshot:?}"));
    assert_ne!(first_driver, second_driver);
    assert_ne!(rescuer, first_driver);
    assert_ne!(rescuer, second_driver);
    block_on(first).unwrap();
    block_on(second).unwrap();
}

#[test]
fn external_roots_run_while_the_last_rescuer_keeps_self_waking() {
    for budget in [1, 2] {
        // At budget 1 the standby takes over the original lane. At 2 a
        // single other owner must accept both a rescue and fresh roots.
        let rt = Builder::new_multi_thread()
            .worker_threads(2)
            .cpu_budget(budget)
            .build()
            .unwrap();
        let (started, rescued) = mpsc::channel();
        let (release, hold) = mpsc::channel();
        let stop = Arc::new(AtomicBool::new(false));
        let flag = stop.clone();
        let parent = rt.spawn(async move {
            let from = worker_id().unwrap();
            let child = spawn(async move {
                started.send((from, worker_id().unwrap())).unwrap();
                churn(flag).await;
            });
            hold.recv_timeout(3 * LIMIT).unwrap();
            child.await.unwrap();
        });
        let result = rescued.recv_timeout(LIMIT);
        let (sent, ran) = mpsc::channel();
        let mut roots = Vec::new();
        for _ in 0..2 {
            let sent = sent.clone();
            roots.push(rt.spawn(async move {
                sent.send(worker_id().unwrap()).unwrap();
            }));
        }
        let a = ran.recv_timeout(LIMIT);
        let b = ran.recv_timeout(LIMIT);
        // Always release the spinner and parent before checking outcomes.
        stop.store(true, Relaxed);
        release.send(()).unwrap();
        block_on(parent).unwrap();
        for root in roots {
            block_on(root).unwrap();
        }
        let (from, to) = result.unwrap();
        assert_ne!(from, to);
        assert_eq!(a.unwrap(), to);
        assert_eq!(b.unwrap(), to);
    }
}
