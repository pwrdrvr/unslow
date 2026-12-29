//! Regression tests for the hot-potato stall-rescue livelock and related
//! progressing-destination edge cases.
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Arc, Barrier, OnceLock, mpsc};
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, spawn, worker_id, yield_now};

const LIMIT: Duration = Duration::from_secs(2);

fn run_staggered_livelock(yields_between_polls: usize, label: &str) {
    const OWNERS: usize = 6;
    const LONG_POLL: Duration = Duration::from_millis(18);
    const STAGGER: Duration = Duration::from_millis(3);
    const SHORT_TASKS: usize = 12;

    let rt = Builder::new_multi_thread()
        .worker_threads(OWNERS)
        .cpu_budget(OWNERS)
        .check_interval(Duration::from_micros(250))
        .stall_threshold(Duration::from_micros(500))
        .cooldown(Duration::from_millis(1))
        .build()
        .unwrap();

    let stop = Arc::new(AtomicBool::new(false));
    let entered = Arc::new(Barrier::new(OWNERS + 1));
    let base = Arc::new(OnceLock::new());
    let mut longs = Vec::with_capacity(OWNERS);
    for i in 0..OWNERS {
        let stop = stop.clone();
        let entered = entered.clone();
        let base = base.clone();
        longs.push(rt.spawn(async move {
            entered.wait();
            let mut next = *base.get_or_init(Instant::now) + STAGGER * i as u32;
            if let Some(rem) = next.checked_duration_since(Instant::now()) {
                thread::sleep(rem);
            }
            while !stop.load(Relaxed) {
                next += LONG_POLL;
                if let Some(rem) = next.checked_duration_since(Instant::now()) {
                    thread::sleep(rem);
                }
                for _ in 0..yields_between_polls {
                    yield_now().await;
                }
            }
        }));
    }
    entered.wait();
    let _ = base.get_or_init(Instant::now);
    // Wait until every owner has entered its steady-state staggered loop.
    thread::sleep(LONG_POLL + Duration::from_millis(2));

    let before = rt.metrics();
    let start = Instant::now();
    let (done_tx, done_rx) = mpsc::channel();
    let mut shorts = Vec::with_capacity(SHORT_TASKS);
    for i in 0..SHORT_TASKS {
        let tx = done_tx.clone();
        shorts.push(rt.spawn(async move {
            let _ = tx.send(i);
        }));
        if i % OWNERS == OWNERS - 1 {
            thread::sleep(Duration::from_millis(1));
        }
    }
    drop(done_tx);

    let bound = Duration::from_millis(400);
    let mut completed = 0usize;
    while completed < SHORT_TASKS {
        let Some(remaining) = bound.checked_sub(start.elapsed()) else {
            break;
        };
        match done_rx.recv_timeout(remaining) {
            Ok(_) => completed += 1,
            Err(_) => break,
        }
    }
    let elapsed = start.elapsed();
    let after = rt.metrics();

    stop.store(true, Relaxed);
    rt.block_on(async move {
        for h in longs {
            h.await.unwrap();
        }
        for h in shorts {
            h.await.unwrap();
        }
    });

    let batches = after.batches - before.batches;
    let stall_moves = after.stall_moves - before.stall_moves;
    let checks = after.coordinator_checks - before.coordinator_checks;
    assert_eq!(
        completed, SHORT_TASKS,
        "{label}: only {completed}/{SHORT_TASKS} short tasks finished in {elapsed:?} \
         (batches={batches}, stall_moves={stall_moves}, checks={checks})",
    );
    assert!(
        batches <= OWNERS as u64,
        "{label}: excessive stall-rescue thrashing (batches={batches}, stall_moves={stall_moves}, \
         elapsed={elapsed:?}, checks={checks})",
    );
}

#[test]
fn staggered_long_polls_do_not_livelock_short_work() {
    run_staggered_livelock(1, "hot-potato livelock");
}

#[test]
fn staggered_long_polls_with_short_bursts_do_not_livelock() {
    // A brief multi-poll burst (< check_interval) immediately before
    // re-entering the next long poll makes polls advance by >= 2 in a
    // single scan even though the owner is already blocked again.
    run_staggered_livelock(2, "burst-assisted hot-potato livelock");
}

#[test]
fn a_medium_poll_peer_can_still_rescue_a_blocked_owner() {
    // Poll duration (1 ms) exceeds check_interval (250 us), so each check
    // sees delta <= 1, yet stays well below stall_threshold (15 ms).
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .cpu_budget(2)
        .check_interval(Duration::from_micros(250))
        .stall_threshold(Duration::from_millis(15))
        .cooldown(Duration::from_millis(1))
        .build()
        .unwrap();

    let stop = Arc::new(AtomicBool::new(false));
    let (peer_ready_tx, peer_ready_rx) = mpsc::channel();
    let (child_ran_tx, child_ran_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();

    let peer_stop = stop.clone();
    let peer = rt.spawn(async move {
        let id = worker_id().unwrap();
        peer_ready_tx.send(id).unwrap();
        while !peer_stop.load(Relaxed) {
            thread::sleep(Duration::from_millis(1));
            yield_now().await;
        }
    });
    let peer_id = peer_ready_rx.recv_timeout(LIMIT).unwrap();

    let blocked = rt.spawn(async move {
        let origin = worker_id().unwrap();
        let child = spawn(async move {
            child_ran_tx.send((origin, worker_id().unwrap())).unwrap();
        });
        release_rx.recv_timeout(LIMIT).unwrap();
        child.await.unwrap();
    });

    let rescued = child_ran_rx.recv_timeout(Duration::from_millis(500));
    stop.store(true, Relaxed);
    let _ = release_tx.send(());
    rt.block_on(blocked).unwrap();
    rt.block_on(peer).unwrap();

    let (origin, helper) = rescued.expect("medium-poll progressing peer failed to rescue child");
    assert_ne!(origin, helper);
    assert_eq!(helper, peer_id);
}

#[test]
fn a_slow_poll_peer_can_still_rescue_a_permanently_blocked_owner() {
    // Owner 0 blocks indefinitely waiting on its own child. Owner 1 runs
    // finite 12 ms polls (> stall_threshold). Once Owner 0 is stuck much
    // longer than Owner 1's poll cadence, Owner 1 must rescue the child.
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .cpu_budget(2)
        .check_interval(Duration::from_micros(250))
        .stall_threshold(Duration::from_millis(1))
        .cooldown(Duration::from_millis(1))
        .build()
        .unwrap();

    let stop = Arc::new(AtomicBool::new(false));
    let (peer_ready_tx, peer_ready_rx) = mpsc::channel();
    let (child_ran_tx, child_ran_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();

    let peer_stop = stop.clone();
    let peer = rt.spawn(async move {
        let id = worker_id().unwrap();
        peer_ready_tx.send(id).unwrap();
        while !peer_stop.load(Relaxed) {
            thread::sleep(Duration::from_millis(12));
            yield_now().await;
        }
    });
    let peer_id = peer_ready_rx.recv_timeout(LIMIT).unwrap();

    let blocked = rt.spawn(async move {
        let origin = worker_id().unwrap();
        let child = spawn(async move {
            child_ran_tx.send((origin, worker_id().unwrap())).unwrap();
        });
        release_rx.recv_timeout(LIMIT).unwrap();
        child.await.unwrap();
    });

    let rescued = child_ran_rx.recv_timeout(Duration::from_millis(500));
    stop.store(true, Relaxed);
    let _ = release_tx.send(());
    rt.block_on(blocked).unwrap();
    rt.block_on(peer).unwrap();

    let (origin, helper) =
        rescued.expect("slow-poll peer failed to rescue child behind permanently blocked owner");
    assert_ne!(origin, helper);
    assert_eq!(helper, peer_id);
}
