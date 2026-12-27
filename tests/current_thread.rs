use std::future::{pending, poll_fn};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;
use std::sync::mpsc;
use std::task::Poll;
use std::thread;
use std::time::Duration;
use tokio::sync::oneshot;
use unslow::{Builder, Handle, spawn, worker_id, yield_now};

#[cfg(feature = "tokio")]
#[test]
fn a_self_waking_root_allows_a_bounded_batch_of_listener_registrations() {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicUsize, Ordering};

    for interval in [None, Some(1), Some(6)] {
        let mut builder = Builder::new_current_thread();
        if let Some(n) = interval {
            builder.event_interval(n);
        }
        let rt = builder.enable_all().build().unwrap();
        let registered = Arc::new(AtomicUsize::new(0));
        for _ in 0..24 {
            let counter = registered.clone();
            drop(rt.spawn(async move {
                counter.fetch_add(1, Ordering::Relaxed);
                pending::<()>().await;
            }));
        }
        rt.block_on(yield_now());
        assert_eq!(
            registered.load(Ordering::Relaxed),
            interval.unwrap_or(24) as usize
        );
        // Register any remainder, then verify that a completely idle lane
        // does not lose the first task submitted to it.
        rt.block_on(rt.spawn(async {})).unwrap();
        assert_eq!(registered.load(Ordering::Relaxed), 24);
        assert_eq!(rt.block_on(rt.spawn(async { 7 })).unwrap(), 7);
    }
}

#[test]
fn only_runtime_block_on_drives_tasks() {
    let rt = Builder::new_current_thread()
        .cpu_budget(2)
        .worker_threads(8)
        .build()
        .unwrap();
    assert_eq!(rt.metrics().worker_threads, 0);
    assert_eq!(rt.metrics().owners, 1);
    let child = {
        let _guard = rt.enter();
        spawn(async {
            assert_eq!(worker_id(), Some(0));
            spawn(async {
                yield_now().await;
                assert_eq!(worker_id(), Some(0));
                thread::current().id()
            })
            .await
            .unwrap()
        })
    };
    rt.handle().block_on(yield_now());
    assert_eq!(rt.metrics().polls, 0);
    assert!(!child.is_finished());
    let caller = Rc::new(thread::current().id());
    rt.block_on(async {
        assert_eq!(worker_id(), None);
        assert_eq!(child.await.unwrap(), *caller);
        assert_eq!(worker_id(), None);
    });
    assert_eq!(rt.metrics().nested_spawns, 1);
    assert_eq!(rt.metrics().coordinator_checks, 0);
    assert_eq!(rt.metrics().live, 0);
    assert!(Handle::try_current().is_err());
}

#[test]
fn a_yielded_task_survives_a_change_of_caller() {
    let rt = Builder::new_current_thread().build().unwrap();
    let (tx, rx) = oneshot::channel();
    let job = rt.spawn(async move {
        tx.send(thread::current().id()).unwrap();
        yield_now().await;
        thread::current().id()
    });
    assert_eq!(rt.block_on(rx).unwrap(), thread::current().id());
    assert_eq!(rt.metrics().queued, 1);
    assert!(!job.is_finished());
    thread::scope(|s| {
        s.spawn(|| assert_eq!(rt.block_on(job).unwrap(), thread::current().id()));
    });
}

#[test]
fn a_wake_while_idle_is_retained_for_the_next_call() {
    let rt = Builder::new_current_thread().build().unwrap();
    let (ready, started) = oneshot::channel();
    let (resume, resumed) = oneshot::channel();
    let job = rt.spawn(async move {
        ready.send(()).unwrap();
        resumed.await.unwrap()
    });
    rt.block_on(started).unwrap();
    assert_eq!(rt.metrics().queued, 0);
    resume.send(42).unwrap();
    rt.handle().block_on(yield_now());
    assert_eq!(rt.metrics().queued, 1);
    assert_eq!(rt.block_on(job).unwrap(), 42);
}

#[test]
fn self_waking_roots_and_tasks_both_progress() {
    let rt = Builder::new_current_thread().build().unwrap();
    let job = rt.spawn(async {
        loop {
            yield_now().await;
        }
    });
    rt.block_on(async {
        for _ in 0..32 {
            yield_now().await;
        }
    });
    assert!(rt.metrics().polls >= 32);
    job.abort();
    assert!(rt.block_on(job).unwrap_err().is_cancelled());
}

#[test]
fn each_waiter_polls_its_own_root_and_can_inherit_the_queue() {
    const LIMIT: Duration = Duration::from_secs(5);
    for panic in [false, true] {
        let rt = &Builder::new_current_thread().build().unwrap();
        thread::scope(|s| {
            let (started, starting) = mpsc::channel();
            let (release, released) = oneshot::channel();
            let (finish, finished) = oneshot::channel();
            let owner = s.spawn(move || {
                let result = catch_unwind(AssertUnwindSafe(|| {
                    rt.block_on(async {
                        started.send(thread::current().id()).unwrap();
                        released.await.unwrap();
                        // No further injection after this root exits. The
                        // waiter needs a notification on ownership release.
                        drop(spawn(async move {
                            finish.send(thread::current().id()).unwrap()
                        }));
                        assert!(!panic, "root panic");
                    });
                }));
                assert_eq!(result.is_err(), panic);
                assert!(Handle::try_current().is_err());
            });
            let driver = starting.recv_timeout(LIMIT).unwrap();
            let (events, next) = mpsc::channel();
            let (wake, mut external) = oneshot::channel();
            let waiter = s.spawn(move || {
                let here = Rc::new(thread::current().id());
                rt.block_on(async {
                    // Signal after registering our own waker. Even if the
                    // send races us, this poll must first return Pending.
                    let mut first = true;
                    poll_fn(|cx| {
                        let result = std::pin::Pin::new(&mut external).poll(cx);
                        if first {
                            first = false;
                            assert!(result.is_pending());
                            events.send(*here).unwrap();
                        }
                        result
                    })
                    .await
                    .unwrap();
                    events.send(thread::current().id()).unwrap();
                    assert_eq!(finished.await.unwrap(), *here);
                });
            });
            let waiting = next.recv_timeout(LIMIT).unwrap();
            wake.send(()).unwrap();
            assert_eq!(next.recv_timeout(LIMIT).unwrap(), waiting);
            // With two roots waiting, an external submission must wake the
            // caller that can actually drive the queue.
            let (tx, rx) = mpsc::channel();
            drop(rt.spawn(async move { tx.send(thread::current().id()).unwrap() }));
            assert_eq!(rx.recv_timeout(LIMIT).unwrap(), driver);
            release.send(()).unwrap();
            owner.join().unwrap();
            waiter.join().unwrap();
        });
    }
}

#[test]
fn concurrent_callers_never_poll_spawned_tasks_in_parallel() {
    use std::sync::{Arc, Barrier, Mutex};

    let rt = Builder::new_current_thread().build().unwrap();
    let start = Barrier::new(6);
    let polling = Arc::new(Mutex::new(()));
    thread::scope(|s| {
        for _ in 0..6 {
            s.spawn(|| {
                start.wait();
                for _ in 0..32 {
                    let polling = polling.clone();
                    rt.block_on(rt.spawn(async move {
                        yield_now().await;
                        let _exclusive = polling.try_lock().expect("concurrent task polls");
                        thread::yield_now();
                    }))
                    .unwrap();
                }
            });
        }
    });
    assert_eq!(rt.metrics().live, 0);
}

#[test]
fn panics_restore_context_and_leave_queued_work_runnable() {
    let rt = Builder::new_current_thread().build().unwrap();
    let (tx, rx) = oneshot::channel();
    let task = rt.spawn(async move {
        tx.send(()).unwrap();
        yield_now().await;
        7
    });
    assert!(
        catch_unwind(AssertUnwindSafe(|| rt.block_on(async {
            rx.await.unwrap();
            rt.block_on(async {});
        })))
        .is_err()
    );
    assert!(Handle::try_current().is_err());
    assert_eq!(rt.block_on(task).unwrap(), 7);
    let failed = rt.spawn(async { Handle::current().block_on(async {}) });
    assert!(rt.block_on(failed).unwrap_err().is_panic());
    assert_eq!(rt.block_on(rt.spawn(async { 42 })).unwrap(), 42);
}

#[test]
fn shutdown_closes_dormant_and_unpolled_tasks_and_tolerates_stale_wakes() {
    for background in [false, true] {
        let rt = Builder::new_current_thread().build().unwrap();
        let handle = rt.handle().clone();
        let (tx, rx) = oneshot::channel();
        let dormant = rt.spawn(async {
            tx.send(()).unwrap();
            pending::<()>().await;
        });
        rt.block_on(rx).unwrap();
        let stale = rt.block_on(poll_fn(|cx| Poll::Ready(cx.waker().clone())));
        let queued = rt.spawn(async { panic!("must never be polled") });
        if background {
            rt.shutdown_background();
        } else {
            drop(rt);
        }
        stale.wake();
        for job in [dormant, queued, handle.spawn(async {})] {
            assert!(unslow::block_on(job).unwrap_err().is_cancelled());
        }
        assert_eq!(handle.metrics().live, 0);
    }
}

#[cfg(feature = "tokio")]
#[test]
fn timers_run_independently_but_unslow_tasks_require_a_caller() {
    let rt = Builder::new_current_thread()
        .enable_time()
        .separate_driver(true)
        .build()
        .unwrap();
    let caller = thread::current().id();
    let (tx, rx) = oneshot::channel();
    rt.handle().block_on(async {
        tokio::time::sleep(Duration::from_millis(1)).await;
        tokio::spawn(async move {
            assert_ne!(thread::current().id(), caller);
            assert_eq!(worker_id(), None);
            let job = spawn(async {
                tokio::time::sleep(Duration::from_millis(1)).await;
                (thread::current().id(), worker_id())
            });
            assert!(tx.send(job).is_ok());
        })
        .await
        .unwrap()
    });
    let job = unslow::block_on(rx).unwrap();
    assert!(!job.is_finished());
    assert_eq!(rt.block_on(job).unwrap(), (caller, Some(0)));
}

#[cfg(feature = "tokio")]
#[test]
fn loopback_io_wakes_root_and_spawned_task() {
    use unslow::io::{AsyncReadExt, AsyncWriteExt};
    use unslow::net::{TcpListener, TcpStream};

    let rt = Builder::new_current_thread().enable_io().build().unwrap();
    let caller = thread::current().id();
    rt.block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let byte = stream.read_u8().await.unwrap();
            assert_eq!(thread::current().id(), caller);
            assert_eq!(worker_id(), Some(0));
            stream.write_u8(byte + 1).await.unwrap();
        });
        let mut client = TcpStream::connect(addr).await.unwrap();
        client.write_u8(41).await.unwrap();
        assert_eq!(client.read_u8().await.unwrap(), 42);
        server.await.unwrap();
        assert_eq!(worker_id(), None);
    });
}

#[cfg(feature = "tokio")]
#[test]
fn local_runtime_keeps_rc_tasks_local_and_movable_tasks_on_unslow() {
    let rt = unslow::runtime::LocalRuntime::new().unwrap();
    let current = thread::current().id();
    let outer = Rc::new(21);
    let local = rt.spawn_local(async move {
        assert_eq!(worker_id(), None);
        assert_eq!(thread::current().id(), current);
        let n = *outer;
        spawn(async move {
            assert_eq!(worker_id(), Some(0));
            assert_eq!(thread::current().id(), current);
            assert_eq!(unslow::runtime::worker_index(), Some(0));
            tokio::time::sleep(Duration::from_millis(1)).await;
            n * 2
        })
        .await
        .unwrap()
    });
    assert_eq!(rt.block_on(local).unwrap(), 42);
    assert_eq!(rt.metrics().spawns, 1);
    let queued = rt.spawn(pending::<()>());
    drop(rt);
    assert!(unslow::block_on(queued).unwrap_err().is_cancelled());
}

#[test]
fn index_reports_driver_even_while_polling_its_root() {
    let rt = Builder::new_current_thread().build().unwrap();
    rt.block_on(async {
        assert_eq!(worker_id(), None);
        assert_eq!(unslow::runtime::worker_index(), Some(0));
    });
    rt.handle().block_on(async {
        assert_eq!(unslow::runtime::worker_index(), None);
    });
}

#[cfg(feature = "tokio")]
#[test]
fn a_yielding_child_leaves_room_for_socket_and_timer_progress() {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::Instant;
    use unslow::io::{AsyncReadExt, AsyncWriteExt};
    use unslow::net::{TcpListener, TcpStream};

    for (separate, interval) in [
        (true, None),
        (false, None),
        (false, Some(1)),
        (false, Some(6)),
    ] {
        let mut builder = Builder::new_current_thread();
        if let Some(n) = interval {
            builder.event_interval(n);
        }
        let rt = builder
            .enable_all()
            .separate_driver(separate)
            .build()
            .unwrap();
        rt.block_on(async {
            let done = Arc::new(AtomicBool::new(false));
            let stop = done.clone();
            let (ready, started) = oneshot::channel();
            let spinner = spawn(async move {
                let limit = Instant::now() + Duration::from_secs(5);
                ready.send(()).unwrap();
                let mut count = 0usize;
                while !stop.load(Ordering::Acquire) {
                    assert!(Instant::now() < limit, "timer or I/O starved");
                    count += 1;
                    yield_now().await;
                }
                count
            });
            started.await.unwrap();
            let timer = spawn(tokio::time::sleep(Duration::from_millis(2)));
            let socket = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = socket.local_addr().unwrap();
            let server = spawn(async move {
                let (mut stream, _) = socket.accept().await.unwrap();
                let byte = stream.read_u8().await.unwrap();
                stream.write_u8(byte + 1).await.unwrap();
            });
            let client = spawn(async move {
                let mut stream = TcpStream::connect(addr).await.unwrap();
                stream.write_u8(41).await.unwrap();
                stream.read_u8().await.unwrap()
            });
            assert_eq!(client.await.unwrap(), 42);
            server.await.unwrap();
            timer.await.unwrap();
            done.store(true, Ordering::Release);
            assert!(spinner.await.unwrap() > 0);
        });
    }
}

// One synchronous poll owns the sole lane. Only a separate reactor can let
// a stock timer task proceed before that poll returns. In both modes a
// sibling in the Unslow queue must wait for the caller.
#[cfg(feature = "tokio")]
#[test]
fn a_blocked_caller_distinguishes_driver_progress_from_sibling_progress() {
    for separate in [false, true] {
        let rt = Builder::new_current_thread()
            .enable_all()
            .separate_driver(separate)
            .build()
            .unwrap();
        let (holding, held) = mpsc::channel();
        let (release, resume) = mpsc::channel();
        let (timer, fired) = mpsc::channel();
        let (peer, sibling) = mpsc::channel();
        let limit = Duration::from_secs(3);
        let outside = thread::spawn(move || {
            held.recv_timeout(limit).unwrap();
            if separate {
                fired.recv_timeout(limit).expect("stock timer did not run");
            } else {
                assert!(matches!(fired.try_recv(), Err(mpsc::TryRecvError::Empty)));
            }
            assert!(matches!(sibling.try_recv(), Err(mpsc::TryRecvError::Empty)));
            release.send(()).unwrap();
            if !separate {
                fired.recv_timeout(limit).unwrap();
            }
            sibling.recv_timeout(limit).unwrap();
        });
        let first = rt.spawn(async move {
            let stock = tokio::spawn(async move {
                tokio::time::sleep(Duration::from_millis(2)).await;
                timer.send(()).unwrap();
            });
            let second = spawn(async move {
                peer.send(()).unwrap();
            });
            holding.send(()).unwrap();
            resume.recv_timeout(2 * limit).unwrap();
            stock.await.unwrap();
            second.await.unwrap();
        });
        rt.block_on(first).unwrap();
        outside.join().unwrap();
    }
}

#[cfg(feature = "tokio")]
#[test]
fn idle_reactor_accepts_root_submissions_and_foreign_wakes() {
    let rt = Builder::new_current_thread().enable_all().build().unwrap();
    let here = thread::current().id();
    let (tx, rx) = mpsc::channel::<(oneshot::Sender<()>, oneshot::Sender<()>)>();
    let handle = rt.handle().clone();
    let producer = thread::spawn(move || {
        for _ in 0..32 {
            let (signal, done) = rx.recv_timeout(Duration::from_secs(5)).unwrap();
            signal.send(()).unwrap();
            let child = handle.spawn(async { thread::current().id() });
            assert_eq!(unslow::block_on(child).unwrap(), here);
            done.send(()).unwrap();
        }
    });
    rt.block_on(async {
        tokio::time::timeout(Duration::from_secs(10), async {
            for _ in 0..32 {
                // Let the empty lane register its adapter waker. A root
                // submission must reactivate it without a pool worker.
                yield_now().await;
                let (release, wait) = oneshot::channel();
                let child = spawn(async move {
                    wait.await.unwrap();
                    thread::current().id()
                });
                yield_now().await;
                let (done, complete) = oneshot::channel();
                tx.send((release, done)).unwrap();
                assert_eq!(child.await.unwrap(), here);
                complete.await.unwrap();
            }
        })
        .await
        .expect("caller lane stalled");
    });
    producer.join().unwrap();
    assert_eq!(rt.metrics().spawns, 64);
    assert_eq!(rt.metrics().live, 0);
}
