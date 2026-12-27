//! Progress at owner queue boundaries. These checks observe application
//! events and do not require a particular stealing or overflow policy.

use std::cell::Cell;
use std::future::poll_fn;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::task::Poll;
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, spawn};

const LIMIT: Duration = Duration::from_secs(3);

#[test]
fn an_arrival_during_the_park_callback_needs_no_second_wake() {
    thread_local! {
        static HOLD_NEXT_PARK: Cell<bool> = const { Cell::new(false) };
    }
    let (parked, at_park) = mpsc::channel();
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .check_interval(10 * LIMIT)
        .on_thread_park(move || {
            if HOLD_NEXT_PARK.replace(false) {
                let (resume, held) = mpsc::channel();
                parked.send((thread::current().id(), resume)).unwrap();
                let _ = held.recv_timeout(4 * LIMIT);
            }
        })
        .build()
        .unwrap();

    // Arm only the worker that actually ran this root, never a startup park.
    let deadline = Instant::now() + 3 * LIMIT;
    drop(rt.spawn(async { HOLD_NEXT_PARK.set(true) }));
    let (owner, resume) = at_park.recv_timeout(LIMIT).unwrap();
    let (entered, blocked) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    drop(rt.spawn(async move {
        entered.send(thread::current().id()).unwrap();
        let _ = hold.recv_timeout(3 * LIMIT);
    }));
    assert_ne!(blocked.recv_timeout(LIMIT).unwrap(), owner);

    // The notification for this arrival precedes the worker's actual wait.
    // Keep its peer unavailable until we have observed the result.
    let (report, ran) = mpsc::channel();
    drop(rt.spawn(async move { report.send(thread::current().id()).unwrap() }));
    resume.send(()).unwrap();
    let result = ran.recv_timeout(LIMIT);
    assert!(Instant::now() < deadline, "worker holds may have expired");
    release.send(()).unwrap();
    rt.shutdown_timeout(LIMIT);
    assert_eq!(result.expect("arrival stranded at park"), owner);
}

#[test]
fn self_woken_parent_can_release_a_blocked_child_with_or_without_a_backlog() {
    for fill in [0, 256] {
        let rt = Builder::new_multi_thread()
            .worker_threads(3)
            // Allow time to enqueue the child and finish the first poll
            // before an ordinary preemption could trigger rescue.
            .stall_threshold(Duration::from_millis(10))
            .build()
            .unwrap();
        let mut peers = Vec::new();
        let mut jobs = Vec::new();
        // In the full case neither peer may drain the backlog before
        // the child takes over the original worker.
        if fill != 0 {
            for _ in 0..2 {
                let (entered, started) = mpsc::channel();
                let (release, hold) = mpsc::channel();
                peers.push(release);
                jobs.push(rt.spawn(async move {
                    entered.send(()).unwrap();
                    hold.recv_timeout(4 * LIMIT).unwrap();
                }));
                started.recv_timeout(LIMIT).unwrap();
            }
        }
        let (challenge, started) = mpsc::channel();
        let (answer, reply) = mpsc::sync_channel(0);
        let (finished, done) = mpsc::channel();
        drop(rt.spawn(async move {
            let mut child = Some(async move {
                challenge.send(thread::current().id()).unwrap();
                for peer in peers {
                    peer.send(()).unwrap();
                }
                reply.recv_timeout(2 * LIMIT).unwrap();
            });
            let jobs = poll_fn(move |cx| {
                if let Some(child) = child.take() {
                    jobs.extend((0..fill).map(|_| spawn(async {})));
                    jobs.push(spawn(child));
                    cx.waker().wake_by_ref();
                    return Poll::Pending;
                }
                // A parent that ran before the child could pre-send the
                // answer and make this test pass without a blocked poll.
                let waiting = started.try_recv().expect("child did not start first");
                assert_ne!(waiting, thread::current().id());
                // A zero-capacity reply can only succeed when the child
                // is receiving, even if it was paused after the challenge.
                let deadline = Instant::now() + LIMIT;
                loop {
                    match answer.try_send(()) {
                        Ok(()) => break,
                        Err(mpsc::TrySendError::Full(())) if Instant::now() < deadline => {
                            thread::yield_now();
                        }
                        Err(e) => panic!("child did not wait for parent: {e}"),
                    }
                }
                Poll::Ready(std::mem::take(&mut jobs))
            })
            .await;
            for job in jobs {
                job.await.unwrap();
            }
            finished.send(()).unwrap();
        }));
        let result = done.recv_timeout(LIMIT);
        rt.shutdown_timeout(LIMIT);
        result.unwrap_or_else(|e| panic!("blocked child, fill={fill}: {e}"));
    }
}

struct Chain {
    slow: bool,
    deadline: Instant,
    turns: AtomicUsize,
    stop: AtomicBool,
    drained: mpsc::Sender<()>,
}

fn next_child(chain: Arc<Chain>) {
    if chain.stop.load(SeqCst) {
        let _ = chain.drained.send(());
        return;
    }
    if Instant::now() >= chain.deadline {
        // A failed run must not leave a producer alive. Only an explicit
        // stop above can acknowledge successful completion.
        return;
    }
    if chain.slow {
        // Vary the cost of the poll, not the timing of the submissions.
        thread::sleep(Duration::from_micros(5));
    }
    chain.turns.fetch_add(1, SeqCst);
    drop(spawn(async move { next_child(chain) }));
}

#[test]
fn external_roots_get_a_turn_during_both_slow_and_fast_hot_chains() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    for slow in [true, false] {
        let (drained, stopped) = mpsc::channel();
        let deadline = Instant::now() + LIMIT;
        let chain = Arc::new(Chain {
            slow,
            deadline,
            turns: AtomicUsize::new(0),
            stop: AtomicBool::new(false),
            drained,
        });
        let start = chain.clone();
        drop(rt.spawn(async move { next_child(start) }));
        let mut previous = 0;
        for _ in 0..32 {
            // Require real child progress between distinct admissions.
            while chain.turns.load(SeqCst) == previous {
                assert!(Instant::now() < deadline, "hot chain stalled");
                thread::yield_now();
            }
            let (report, ran) = mpsc::channel();
            let active = chain.clone();
            drop(rt.spawn(async move {
                report.send(active.turns.load(SeqCst)).unwrap();
            }));
            // Count only bypasses after submission returned. The worker
            // may already have run this root before the caller resumes.
            let submitted = chain.turns.load(SeqCst);
            let observed = ran
                .recv_timeout(deadline.saturating_duration_since(Instant::now()))
                .expect("external root starved");
            let bypasses = observed.saturating_sub(submitted);
            assert!(bypasses <= 32, "slow={slow}: {bypasses} children ran first");
            previous = observed;
        }
        chain.stop.store(true, SeqCst);
        stopped.recv_timeout(LIMIT).unwrap();
    }
    rt.shutdown_timeout(LIMIT);
}
