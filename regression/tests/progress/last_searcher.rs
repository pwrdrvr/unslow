// Adapted from Tokio rt_last_searcher.rs at dea7a470b6.
// Copyright (c) Tokio Contributors. See ../../licenses/TOKIO-MIT.

use super::tokio;
use std::future::Future;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use tokio::runtime::{Builder, Runtime};

const LIMIT: Duration = Duration::from_secs(10);
const ROUNDS: usize = 100;

fn runtime(workers: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .unwrap()
}

/// Alternate between a pool that has settled and one that is still parking.
fn settle(round: usize) {
    if round.is_multiple_of(2) {
        thread::sleep(Duration::from_millis(1));
    }
}

/// Runs `event` outside the pool while a submitted task blocks its worker. The
/// task fails if the event needs that worker to complete.
fn while_blocked(rt: &Runtime, event: impl Future<Output = ()>) {
    let (release, wait) = mpsc::channel();
    let (started, start) = mpsc::channel();
    let blocker = rt.spawn(async move {
        started.send(()).unwrap();
        wait.recv_timeout(LIMIT).is_ok()
    });
    start.recv_timeout(LIMIT).unwrap();
    rt.block_on(event);
    // Fails if the blocker gave up, which the assertion below reports.
    let _ = release.send(());
    assert!(rt.block_on(blocker).unwrap(), "driver had no owner");
}

#[test]
fn timers_fire_while_the_searcher_is_blocked() {
    for workers in [2, 4] {
        let rt = runtime(workers);
        for round in 0..ROUNDS {
            settle(round);
            while_blocked(&rt, async {
                tokio::time::sleep(Duration::from_millis(1)).await;
            });
        }
    }
}

#[cfg(unix)]
#[test]
fn sockets_are_ready_while_the_searcher_is_blocked() {
    use std::io::Write;
    use tokio::io::AsyncReadExt;

    for workers in [2, 4] {
        let rt = runtime(workers);
        let (mut near, far) = std::os::unix::net::UnixStream::pair().unwrap();
        far.set_nonblocking(true).unwrap();
        let mut far = {
            let _guard = rt.enter();
            tokio::net::UnixStream::from_std(far).unwrap()
        };
        for round in 0..ROUNDS {
            settle(round);
            let near = &mut near;
            let far = &mut far;
            while_blocked(&rt, async move {
                // Consume cached readiness so that the read has to wait for a
                // new event from the driver.
                let mut byte = [0];
                assert!(far.try_read(&mut byte).is_err());
                near.write_all(&[round as u8]).unwrap();
                assert_eq!(far.read_u8().await.unwrap(), round as u8);
            });
        }
    }
}

#[test]
fn later_submissions_run_while_the_searcher_is_blocked() {
    for workers in [2, 4] {
        let rt = runtime(workers);
        for round in 0..ROUNDS {
            settle(round);
            let (started, start) = mpsc::channel();
            let (release, wait) = mpsc::channel();
            let blocker = rt.spawn(async move {
                started.send(()).unwrap();
                wait.recv_timeout(LIMIT).is_ok()
            });
            start.recv_timeout(LIMIT).unwrap();
            drop(rt.spawn(async move {
                let _ = release.send(());
            }));
            assert!(rt.block_on(blocker).unwrap(), "injected task was stranded");
        }
    }
}

#[test]
fn local_tasks_run_while_the_searcher_is_blocked() {
    for workers in [2, 4] {
        let rt = runtime(workers);
        for round in 0..ROUNDS {
            settle(round);
            let blocker = rt.spawn(async move {
                let (release, wait) = mpsc::channel();
                drop(tokio::spawn(async move {
                    let _ = release.send(());
                }));
                // Displace the first child from the private LIFO slot.
                drop(tokio::spawn(async {}));
                wait.recv_timeout(LIMIT).is_ok()
            });
            assert!(rt.block_on(blocker).unwrap(), "local task was stranded");
        }
    }
}

/// Every task needs its own worker, so each searcher that finds work has to
/// keep the chain of wakeups going until the last task has started.
#[test]
fn a_burst_reaches_every_worker() {
    for workers in [2, 4] {
        let rt = runtime(workers);
        for round in 0..ROUNDS {
            settle(round);
            let running = Arc::new(AtomicUsize::new(0));
            let tasks: Vec<_> = (0..workers)
                .map(|_| {
                    let running = running.clone();
                    rt.spawn(async move {
                        running.fetch_add(1, SeqCst);
                        let limit = Instant::now() + LIMIT;
                        while running.load(SeqCst) != workers {
                            if Instant::now() > limit {
                                return false;
                            }
                            thread::sleep(Duration::from_micros(50));
                        }
                        true
                    })
                })
                .collect();
            for task in tasks {
                assert!(rt.block_on(task).unwrap(), "a queued task was stranded");
            }
        }
    }
}
