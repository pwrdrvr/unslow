//! Exercise the same multi-thread contract on stock Tokio and Unslow.
//! Channels establish the schedule. Timeouts only bound failures.

use std::future::poll_fn;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::task::Poll;
use std::thread;
use std::time::{Duration, Instant};

const LIMIT: Duration = Duration::from_secs(3);

macro_rules! contract {
    () => {
        use super::*;
        use rt::runtime::{Builder, Handle, Runtime};
        use rt::task::{JoinHandle, block_in_place, yield_now};

        fn single() -> Runtime {
            Builder::new_multi_thread()
                .worker_threads(1)
                .build()
                .unwrap()
        }

        // A broken reentrant block_on could otherwise wedge Runtime::drop.
        pub(super) fn finish<T: 'static>(pool: Runtime, job: JoinHandle<T>) -> T {
            let deadline = Instant::now() + LIMIT;
            while !job.is_finished() {
                if Instant::now() >= deadline {
                    pool.shutdown_background();
                    panic!("task did not finish");
                }
                thread::park_timeout(Duration::from_millis(1));
            }
            pool.block_on(job).unwrap()
        }

        #[test]
        fn inline_borrowed_closure_and_result() {
            let caller = thread::current().id();
            let local = Rc::new(42);
            let copy = block_in_place(|| {
                assert_eq!(thread::current().id(), caller);
                local.clone()
            });
            assert!(Rc::ptr_eq(&local, &copy));
            single().block_on(async {
                let result = block_in_place(|| {
                    Handle::current().block_on(async {
                        yield_now().await;
                        block_in_place(|| local.clone())
                    })
                });
                assert!(Rc::ptr_eq(&local, &result));
                assert_eq!(thread::current().id(), caller);
            });
        }

        #[test]
        fn worker_reentry_and_unwind_restore_the_blocking_boundary() {
            let pool = single();
            let job = pool.spawn(async {
                let me = thread::current().id();
                let error = catch_unwind(|| {
                    block_in_place(|| {
                        block_in_place(|| panic!("inner scope"));
                    });
                })
                .unwrap_err();
                assert_eq!(error.downcast_ref::<&str>(), Some(&"inner scope"));
                assert!(catch_unwind(|| Handle::current().block_on(async {})).is_err());

                // New work is submitted from inside the reentered future,
                // after a handoff that may have found the queue empty.
                let result = block_in_place(|| {
                    Handle::current().block_on(async {
                        assert_eq!(thread::current().id(), me);
                        block_in_place(|| Handle::current().block_on(yield_now()));
                        rt::spawn(async { thread::current().id() }).await.unwrap()
                    })
                });
                assert_ne!(me, result);
                assert_eq!(thread::current().id(), me);
                assert!(catch_unwind(|| Handle::current().block_on(async {})).is_err());
                yield_now().await;
                rt::spawn(async { 42 }).await.unwrap()
            });
            assert_eq!(finish(pool, job), 42);
        }

        #[test]
        fn queued_child_progresses_without_repolling_the_blocked_task() {
            let pool = single();
            let polls = Arc::new(AtomicUsize::new(0));
            let job = pool.spawn(poll_fn(move |cx| {
                let turn = polls.fetch_add(1, SeqCst);
                if turn != 0 {
                    return Poll::Ready(turn);
                }
                let me = thread::current().id();
                let wake = cx.waker().clone();
                let (send, receive) = mpsc::channel();
                // This child is already queued when its parent blocks.
                drop(rt::spawn(async move {
                    wake.wake();
                    yield_now().await;
                    send.send(thread::current().id()).unwrap();
                }));
                block_in_place(|| {
                    let child = receive.recv_timeout(LIMIT).unwrap();
                    assert_ne!(me, child);
                    assert_eq!(polls.load(SeqCst), 1);
                });
                Poll::Pending
            }));
            assert_eq!(finish(pool, job), 1);
        }

        pub(super) fn saturate(pool: Runtime) {
            let mut blocked = Vec::new();
            let mut jobs = Vec::new();
            let mut threads = Vec::new();
            for _ in 0..3 {
                let (entered, started) = mpsc::channel();
                let (release, hold) = mpsc::channel();
                let (returned, resumed) = mpsc::channel();
                let job = pool.spawn(async move {
                    let me = thread::current().id();
                    block_in_place(|| {
                        block_in_place(|| {
                            entered.send(thread::current().id()).unwrap();
                            hold.recv_timeout(3 * LIMIT).unwrap();
                        });
                    });
                    assert_eq!(thread::current().id(), me);
                    returned.send(()).unwrap();
                    yield_now().await;
                });
                let id = started.recv_timeout(LIMIT).unwrap();
                assert!(!threads.contains(&id));
                threads.push(id);
                jobs.push(job);
                blocked.push((release, resumed));
            }
            let (send, receive) = mpsc::channel();
            let last = pool.spawn(async move { send.send(thread::current().id()).unwrap() });
            assert!(!threads.contains(&receive.recv_timeout(LIMIT).unwrap()));
            // Return the oldest blocker first. Its replacement may itself
            // still be blocked, so scope exit must not join that thread.
            for (release, resumed) in blocked {
                release.send(()).unwrap();
                resumed.recv_timeout(LIMIT).unwrap();
            }
            let joined = pool.spawn(async move {
                for job in jobs {
                    job.await.unwrap();
                }
                last.await.unwrap();
            });
            finish(pool, joined);
        }

        #[test]
        fn saturated_workers_accept_more_work_before_release() {
            saturate(single());
        }
    };
}

mod stock {
    use ::tokio as rt;
    contract!();
}

mod local {
    use unslow as rt;
    contract!();
}

#[test]
fn saturation_exhausts_the_configured_reserve_without_waiting_for_a_sample() {
    let pool = unslow::Builder::new_multi_thread()
        .cpu_budget(1)
        .threads_per_cpu(2)
        .stall_threshold(10 * LIMIT)
        .build()
        .unwrap();
    local::saturate(pool);
}

#[test]
fn temporary_entry_keeps_the_physical_worker_responsible_for_its_home_queue() {
    use unslow::{Builder, Handle, task::block_in_place};
    let home = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let other = Builder::new_multi_thread()
        .worker_threads(2)
        .build()
        .unwrap();
    let a = home.handle().clone();
    let b = other.handle().clone();
    let task = home.spawn(async move {
        let (send, receive) = mpsc::channel();
        let child = unslow::spawn(async move { send.send(thread::current().id()).unwrap() });
        {
            let _entered = b.enter();
            block_in_place(|| {
                assert_eq!(Handle::current().metrics().num_workers(), 2);
                assert_ne!(receive.recv_timeout(LIMIT).unwrap(), thread::current().id());
                a.block_on(child).unwrap();
                assert_eq!(Handle::current().metrics().num_workers(), 2);
            });
            assert!(catch_unwind(AssertUnwindSafe(|| b.block_on(async {}))).is_err());
        }
        assert_eq!(Handle::current().metrics().num_workers(), 1);
    });
    local::finish(home, task);
}

#[cfg(feature = "tokio")]
#[test]
fn replacement_binds_the_same_driver_but_the_driver_itself_cannot_block() {
    use unslow::{Builder, task::block_in_place};
    let pool = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let job = pool.spawn(async {
        let driver = ::tokio::runtime::Handle::current().id();
        let (send, receive) = mpsc::channel();
        let child = unslow::spawn(async move {
            assert_eq!(::tokio::runtime::Handle::current().id(), driver);
            ::tokio::time::sleep(Duration::from_millis(1)).await;
            ::tokio::spawn(async {
                assert!(unslow::worker_id().is_none());
                assert!(catch_unwind(|| block_in_place(|| ())).is_err());
            })
            .await
            .unwrap();
            send.send(()).unwrap();
        });
        block_in_place(|| receive.recv_timeout(LIMIT).unwrap());
        child.await.unwrap();
    });
    local::finish(pool, job);
}

#[cfg(feature = "tokio")]
#[test]
fn cooperative_budget_survives_blocking_and_unwind() {
    use unslow::task::block_in_place;
    for unwind in [false, true] {
        let rt = unslow::Builder::new_multi_thread()
            .worker_threads(1)
            .enable_all()
            .build()
            .unwrap();
        rt.block_on(rt.spawn(async move {
            let (tx, mut rx) = tokio::sync::mpsc::channel(1024);
            // Fill a channel without spending the caller's cooperative budget.
            for n in 0..1024 {
                tx.try_send(n).unwrap();
            }
            let mut seen = 0;
            std::future::poll_fn(|cx| {
                while let std::task::Poll::Ready(Some(n)) = rx.poll_recv(cx) {
                    assert_eq!(n, seen);
                    seen += 1;
                    if seen == 8 {
                        let result = std::panic::catch_unwind(|| {
                            block_in_place(|| {
                                block_in_place(|| assert!(!unwind, "exit by unwind"));
                            })
                        });
                        assert_eq!(result.is_err(), unwind);
                    }
                }
                assert!(seen > 8 && seen < 1024, "budget was lost after blocking");
                std::task::Poll::Ready(())
            })
            .await;
        }))
        .unwrap();
    }
}

#[cfg(feature = "tokio")]
#[test]
fn blocking_restores_exactly_the_remaining_cooperative_allowance() {
    fn take(cx: &mut std::task::Context<'_>, limit: usize) -> usize {
        for i in 0..limit {
            match tokio::task::coop::poll_proceed(cx) {
                std::task::Poll::Ready(g) => g.made_progress(),
                std::task::Poll::Pending => return i,
            }
        }
        limit
    }
    let rt = unslow::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let run = |spent| {
        rt.block_on(rt.spawn(std::future::poll_fn(move |cx| {
            let before = take(cx, spent);
            if spent != 0 {
                unslow::task::block_in_place(|| unslow::task::block_in_place(|| {}));
            }
            std::task::Poll::Ready((before, take(cx, 4096)))
        })))
        .unwrap()
    };
    let budget = run(0).1;
    assert!((18..4096).contains(&budget));
    assert_eq!(run(17), (17, budget - 17));
    assert_eq!(run(budget), (budget, 0));
}
