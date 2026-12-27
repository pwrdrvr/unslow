//! A producer may block halfway through the lease created by a pressure split.
use std::sync::mpsc;
use std::time::{Duration, Instant};
use unslow::{Builder, Runtime, spawn, worker_id};

const LIMIT: Duration = Duration::from_secs(2);
const STALL: Duration = Duration::from_millis(40);

fn pool(owners: usize, workers: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(workers)
        .cpu_budget(owners)
        .overload_threshold(2)
        .check_interval(Duration::from_micros(500))
        .stall_threshold(STALL)
        .cooldown(10 * LIMIT)
        .build()
        .unwrap()
}

fn check_remainder(owners: usize, workers: usize) {
    let rt = pool(owners, workers);
    let (started, events) = mpsc::channel();
    let (release, gate) = mpsc::channel();
    let parent = rt.spawn(async move {
        let owner = worker_id().unwrap();
        let mut jobs = Vec::new();
        // Exactly one FIFO child and one hot child. The first overload
        // split must leave the second behind the still-running parent.
        for id in 0..2 {
            let started = started.clone();
            jobs.push(spawn(async move {
                started.send((id, owner, worker_id().unwrap())).unwrap();
            }));
        }
        gate.recv_timeout(3 * LIMIT).unwrap();
        for child in jobs {
            child.await.unwrap();
        }
    });
    let first = events.recv_timeout(LIMIT);
    let second = events.recv_timeout(LIMIT);
    let before_release = rt.metrics();
    let _ = release.send(());
    rt.block_on(parent).unwrap();
    assert_eq!(
        before_release.overload_moves, 1,
        "did not exercise the split"
    );
    let (a, origin, helper) = first.unwrap();
    assert_eq!(a, 0);
    assert_ne!(origin, helper);
    let (b, _, other) = second.expect("the pressure lease kept a child behind a blocked poll");
    assert_eq!(b, 1);
    assert_ne!(origin, other);
}

#[test]
fn stalled_producer_can_finish_exporting_to_the_only_receiver() {
    check_remainder(2, 2);
}

#[test]
fn stalled_producer_can_export_to_a_fresh_idle_peer() {
    check_remainder(3, 3);
}

#[test]
fn stalled_producer_can_lease_its_queue_to_a_local_reserve() {
    check_remainder(2, 8);
}

#[test]
fn an_idle_donor_does_not_take_back_a_transfer_during_cooldown() {
    let rt = pool(2, 2);
    let (entered, started) = mpsc::channel();
    let (done, finished) = mpsc::channel();
    let (release_a, hold_a) = mpsc::channel();
    let (release_b, hold_b) = mpsc::channel();
    let (drained, idle) = mpsc::channel();
    let a = rt.spawn(async move {
        let from = worker_id().unwrap();
        let b = spawn(async move {
            let to = worker_id().unwrap();
            let child = spawn(async move { done.send(worker_id().unwrap()).unwrap() });
            entered.send((from, to)).unwrap();
            hold_b.recv_timeout(3 * LIMIT).unwrap();
            child.await.unwrap();
        });
        let filler = spawn(async {});
        hold_a.recv_timeout(2 * LIMIT).unwrap();
        filler.await.unwrap();
        drained.send(()).unwrap();
        b.await.unwrap();
    });
    let (from, to) = started.recv_timeout(LIMIT).unwrap();
    release_a.send(()).unwrap();
    idle.recv_timeout(LIMIT).unwrap();
    assert_ne!(from, to);
    let start = Instant::now();
    let before = rt.metrics().coordinator_checks;
    let early = finished.recv_timeout(4 * STALL);
    let after = rt.metrics().coordinator_checks;
    let _ = release_b.send(());
    rt.block_on(a).unwrap();
    assert!(start.elapsed() < LIMIT);
    assert!(after > before + 2, "coordinator did not sample");
    assert_eq!(early, Err(mpsc::RecvTimeoutError::Timeout));
    assert_eq!(finished.recv_timeout(LIMIT).unwrap(), to);
}

#[test]
fn stalled_receiver_can_use_its_own_reserve_without_sending_back() {
    let rt = pool(2, 4);
    let (started, events) = mpsc::channel();
    let (release_a, hold_a) = mpsc::channel();
    let (release_b, hold_b) = mpsc::channel();
    let a = rt.spawn(async move {
        let from = worker_id().unwrap();
        let b = spawn(async move {
            let to = worker_id().unwrap();
            let child = spawn(async move {
                started.send((from, to, worker_id().unwrap())).unwrap();
            });
            hold_b.recv_timeout(3 * LIMIT).unwrap();
            child.await.unwrap();
        });
        let filler = spawn(async {});
        hold_a.recv_timeout(3 * LIMIT).unwrap();
        filler.await.unwrap();
        b.await.unwrap();
    });
    let result = events.recv_timeout(LIMIT);
    let _ = release_b.send(());
    let _ = release_a.send(());
    rt.block_on(a).unwrap();
    let (from, to, third) = result.expect("a receiver lease blocked a local handoff");
    assert_ne!(from % 2, to % 2, "the first split must reach a peer");
    assert_ne!(third, to);
    assert_eq!(third % 2, to % 2, "the receiver must keep ownership");
}

fn two_stalls(owners: usize) -> (usize, usize, usize) {
    let rt = pool(owners, 3);
    let (started, events) = mpsc::channel();
    let (release_a, hold_a) = mpsc::channel();
    let (release_b, hold_b) = mpsc::channel();
    let a = rt.spawn(async move {
        let first = worker_id().unwrap();
        let b = spawn(async move {
            let second = worker_id().unwrap();
            let c = spawn(async move {
                started.send((first, second, worker_id().unwrap())).unwrap();
            });
            hold_b.recv_timeout(3 * LIMIT).unwrap();
            c.await.unwrap();
        });
        hold_a.recv_timeout(3 * LIMIT).unwrap();
        b.await.unwrap();
    });
    let result = events.recv_timeout(LIMIT);
    let _ = release_b.send(());
    let _ = release_a.send(());
    rt.block_on(a).unwrap();
    result.expect("available worker stayed parked")
}

#[test]
fn two_stalled_polls_can_give_a_single_lane_to_a_third_driver() {
    let (first, second, third) = two_stalls(1);
    assert_ne!(first, second);
    assert_ne!(third, first);
    assert_ne!(third, second);
}

#[test]
fn a_local_handoff_preserves_access_to_an_independent_owner() {
    // Worker 2 is a spare for worker 0. Worker 1 has its own lane.
    assert_eq!(two_stalls(2), (0, 2, 1));
}

#[test]
fn a_receiver_making_progress_can_rescue_the_remaining_child() {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
    let rt = pool(2, 2);
    let stop = Arc::new(AtomicBool::new(false));
    let finish = stop.clone();
    let (entered, ready) = mpsc::channel();
    let (ran, events) = mpsc::channel();
    let (release, gate) = mpsc::channel();
    let a = rt.spawn(async move {
        let origin = worker_id().unwrap();
        let busy = spawn(async move {
            entered.send((origin, worker_id().unwrap())).unwrap();
            while !finish.load(Relaxed) {
                unslow::yield_now().await;
            }
        });
        let child = spawn(async move { ran.send(worker_id().unwrap()).unwrap() });
        gate.recv_timeout(3 * LIMIT).unwrap();
        busy.await.unwrap();
        child.await.unwrap();
    });
    let first = ready.recv_timeout(LIMIT);
    let second = events.recv_timeout(LIMIT);
    stop.store(true, Relaxed);
    let _ = release.send(());
    rt.block_on(a).unwrap();
    let (origin, helper) = first.unwrap();
    assert_ne!(origin, helper);
    assert_eq!(second.expect("progressing receiver skipped"), helper);
}
