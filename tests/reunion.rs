//! Push both members of a conversation away from their common home.
//! Progress must survive a subsequent switch to synchronous replies.
use std::sync::mpsc;
use std::thread;
use std::time::Duration;
use unslow::{Builder, spawn, worker_id};

const LIMIT: Duration = Duration::from_secs(5);
const MESSAGES: usize = 128;

fn double_transfer(enabled: bool) {
    let runtime = Builder::new_multi_thread()
        .worker_threads(3)
        .peer_recovery(enabled)
        .queue_delay(Duration::from_nanos(1))
        .cooldown(Duration::from_micros(50))
        .check_interval(Duration::from_micros(150))
        .stall_threshold(Duration::from_millis(3))
        .build()
        .unwrap();
    let (done, finished) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let parent = runtime.spawn(async move {
        let home = worker_id().unwrap();
        let (first, moved) = mpsc::channel();
        let (both, ready) = mpsc::channel();
        let (start, gate) = mpsc::channel();
        let (last, finish) = mpsc::channel();
        let (tx, mut requests) = tokio::sync::mpsc::channel(1);
        let (answers, mut rx) = tokio::sync::mpsc::channel(1);
        let a = spawn(async move {
            let here = worker_id().unwrap();
            first.send(here).unwrap();
            gate.recv_timeout(LIMIT).unwrap();
            let mut together = None;
            for i in 0..MESSAGES {
                // Give each participant time to suspend. The test still
                // requires a matching wake from the other task.
                thread::sleep(Duration::from_micros(50));
                tx.send(i).await.unwrap();
                let (seq, worker) = rx.recv().await.unwrap();
                assert_eq!(seq, i);
                if Some(worker) == worker_id() {
                    together.get_or_insert(i);
                }
            }
            let before = worker_id().unwrap();
            tx.try_send(MESSAGES).unwrap();
            let after = finish
                .recv_timeout(LIMIT)
                .expect("rescue after asynchronous phase");
            assert_ne!(before, after);
            together
        });
        // Both tasks are born on this lane. While the parent is stuck
        // the first is rescued to one worker and holds it until the next
        // task starts on the only remaining worker.
        let sender = moved.recv_timeout(LIMIT).unwrap();
        assert_ne!(sender, home);
        let b = spawn(async move {
            both.send(worker_id().unwrap()).unwrap();
            for i in 0..MESSAGES {
                assert_eq!(requests.recv().await.unwrap(), i);
                thread::sleep(Duration::from_micros(50));
                answers.send((i, worker_id().unwrap())).await.unwrap();
            }
            assert_eq!(requests.recv().await, Some(MESSAGES));
            last.send(worker_id().unwrap()).unwrap();
        });
        let peer = ready.recv_timeout(LIMIT).unwrap();
        assert_ne!(peer, sender);
        assert_ne!(peer, home);
        start.send(()).unwrap();
        // Hold the home until both peers have completed the switch.
        done.send((a, b)).unwrap();
        hold.recv_timeout(LIMIT).unwrap();
    });
    let (sender, peer) = finished
        .recv_timeout(2 * LIMIT)
        .expect("two stall transfers");
    let together = unslow::block_on(sender).unwrap();
    unslow::block_on(peer).unwrap();
    release.send(()).unwrap();
    unslow::block_on(parent).unwrap();
    let metrics = runtime.metrics();
    assert_eq!(metrics.spawns, 3);
    assert_eq!(metrics.live, 0);
    assert_eq!(
        metrics.moves(),
        metrics.delay_moves + metrics.stall_moves + metrics.overload_moves
    );
    assert_eq!(metrics.peer_moves, u64::from(enabled), "{metrics:?}");
    assert_eq!(together.is_some(), enabled);
    if let Some(first) = together {
        assert!(first >= 8, "not enough observed replies");
    }
    // The deliberate blocking in the final exchange requires one more
    // rescue only after the pair has actually reunited.
    assert!(metrics.stall_moves >= 2 + u64::from(enabled), "{metrics:?}");
}

#[test]
fn two_displaced_tasks_can_reunite_and_then_recover_from_a_block() {
    double_transfer(true);
}

#[test]
fn disabling_recovery_keeps_both_assigned_lanes() {
    double_transfer(false);
}
