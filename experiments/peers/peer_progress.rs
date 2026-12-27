//! Force a pair apart, then exercise real dormant wakes. Placement is
//! opportunistic. Report observed reunions so a run without one is visible.

use std::cell::Cell;
use std::future::poll_fn;
use std::sync::mpsc;
use std::task::{Poll, Waker};
use std::time::Duration;
use unslow::{Builder, JoinHandle, Metrics, Runtime, spawn, worker_id};

const LIMIT: Duration = Duration::from_secs(3);
const ROUNDS: usize = 32;

struct Turn {
    number: usize,
    worker: usize,
    wake: Waker,
}

thread_local! {
    static NEXT: Cell<Option<Turn>> = const { Cell::new(None) };
}

// Publishing the waker inside poll would allow the next wake to race
// Pending. Wait for the polling worker to reach its pre-park callback.
fn pool(reply: impl Fn(Turn) + Send + Sync + 'static) -> (Runtime, mpsc::Receiver<Turn>) {
    let (started, first) = mpsc::channel();
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .stall_threshold(Duration::from_millis(5))
        .cooldown(Duration::from_nanos(1))
        .on_thread_park(move || {
            if let Some(turn) = NEXT.take() {
                if turn.number == 0 {
                    let _ = started.send(turn);
                } else {
                    reply(turn);
                }
            }
        })
        .build()
        .unwrap();
    (rt, first)
}

fn split(first: mpsc::Receiver<Turn>) -> (JoinHandle<()>, Turn, mpsc::Receiver<usize>) {
    let (finished, last) = mpsc::channel();
    let mut number = 0;
    let peer = spawn(poll_fn(move |cx| {
        let worker = worker_id().unwrap();
        if number == ROUNDS + 1 {
            finished.send(worker).unwrap();
            return Poll::Ready(());
        }
        NEXT.set(Some(Turn {
            number,
            worker,
            wake: cx.waker().clone(),
        }));
        number += 1;
        Poll::Pending
    }));
    // The birth worker cannot poll its own child until this wait ends.
    let turn = first.recv_timeout(LIMIT).expect("initial rescue");
    assert_ne!(turn.worker, worker_id().unwrap());
    (peer, turn, last)
}

#[test]
fn a_sender_can_block_on_the_next_reply_after_a_reunion() {
    let (reply, mut replies) = tokio::sync::mpsc::unbounded_channel();
    let (rt, first) = pool(move |turn| {
        let _ = reply.send(turn);
    });
    let (done, result) = mpsc::channel();
    drop(rt.spawn(async move {
        let home = worker_id().unwrap();
        let (peer, mut turn, last) = split(first);
        let mut together = 0;
        for number in 1..=ROUNDS {
            turn.wake.wake();
            turn = replies.recv().await.unwrap();
            assert_eq!(turn.number, number);
            assert_eq!(worker_id(), Some(home));
            together += usize::from(turn.worker == home);
        }
        // If reunited, this wake queues the peer behind the sender. No
        // further wake or spawn can help. The other owner must rescue it.
        turn.wake.wake();
        assert_ne!(last.recv_timeout(LIMIT).expect("final reply"), home);
        peer.await.unwrap();
        done.send((together, turn.worker == home)).unwrap();
    }));
    let observed = result.recv_timeout(2 * LIMIT);
    rt.shutdown_timeout(LIMIT);
    let (together, before_block) = observed.expect("sender stranded");
    eprintln!("peer at home on {together}/{ROUNDS} replies, before blocking: {before_block}");
}

// A sender can issue many distinct wakes in *one* poll without ever
// yielding. Returning the peer to it would require another stall rescue.
fn synchronous_requests(
    metrics: Metrics,
    home: usize,
    mut turn: Turn,
    replies: mpsc::Receiver<Turn>,
) -> usize {
    assert_eq!(worker_id(), Some(home));
    let mut queued_here = 0;
    for number in 1..=ROUNDS {
        turn.wake.wake_by_ref();
        // The birth worker is held and the peer is the only runnable task.
        // A rescue can race this sample, so it is a lower bound.
        queued_here += metrics.worker_local_queue_depth(home);
        turn = replies.recv_timeout(LIMIT).expect("peer stranded");
        assert_eq!(turn.number, number);
        assert_ne!(turn.worker, home);
    }
    turn.wake.wake();
    queued_here
}

fn blocked_sender(foreign: bool) -> usize {
    let (reply, replies) = mpsc::channel();
    let (rt, first) = pool(move |turn| {
        let _ = reply.send(turn);
    });
    let other = foreign.then(|| {
        Builder::new_multi_thread()
            .worker_threads(1)
            .build()
            .unwrap()
    });
    let handle = other.as_ref().map(|rt| rt.handle().clone());
    let metrics = rt.metrics();
    let (done, result) = mpsc::channel();
    drop(rt.spawn(async move {
        let home = worker_id().unwrap();
        let (peer, turn, last) = split(first);
        let count = if let Some(handle) = handle {
            // Both workers have index zero. Keep the real home driver
            // polling while a single task on the other runtime wakes us.
            let (report, count) = mpsc::channel();
            drop(handle.spawn(async move {
                let n = synchronous_requests(metrics, home, turn, replies);
                report.send(n).unwrap();
            }));
            count.recv_timeout(LIMIT).unwrap()
        } else {
            synchronous_requests(metrics, home, turn, replies)
        };
        assert_ne!(last.recv_timeout(LIMIT).expect("final reply"), home);
        peer.await.unwrap();
        done.send(count).unwrap();
    }));
    let observed = result.recv_timeout(2 * LIMIT);
    rt.shutdown_timeout(LIMIT);
    if let Some(other) = other {
        other.shutdown_timeout(LIMIT);
    }
    observed.expect("synchronous requests did not finish")
}

#[test]
fn repeated_wakes_from_one_blocking_poll_still_make_progress() {
    let returned = blocked_sender(false);
    eprintln!("observed {returned} returns behind a single blocked poll");
}

#[test]
fn same_worker_index_in_another_runtime_is_not_home() {
    assert_eq!(blocked_sender(true), 0);
}
