use std::future::{pending, poll_fn};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, Mutex, mpsc};
use std::task::{Context, Poll, Wake, Waker};
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, Handle, Runtime, block_on, spawn, worker_id, yield_now};

const LIMIT: Duration = Duration::from_secs(3);

fn runtime(n: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(n)
        .build()
        .unwrap()
}

fn until(mut condition: impl FnMut() -> bool) {
    let deadline = Instant::now() + LIMIT;
    while !condition() {
        assert!(
            Instant::now() < deadline,
            "timed out waiting for state change"
        );
        thread::sleep(Duration::from_millis(1));
    }
}

#[test]
fn capacity_is_independent_of_physical_threads() {
    for (budget, multiplier, percent, expected) in [
        (2, 4, 25, 2),
        (2, 1, 100, 2),
        (2, 4, 100, 2),
        (4, 1, 25, 1),
        (3, 2, 25, 2),
    ] {
        let rt = Builder::new_multi_thread()
            .cpu_budget(budget)
            .threads_per_cpu(multiplier)
            .busy_target(percent)
            .build()
            .unwrap();
        let m = rt.metrics();
        assert_eq!(m.cpu_budget, budget);
        assert_eq!(m.worker_threads, budget * multiplier);
        assert_eq!(m.owners, expected);
    }
    assert!(
        std::panic::catch_unwind(|| {
            Builder::new_multi_thread().worker_threads(0);
        })
        .is_err()
    );
    assert!(
        Builder::new_multi_thread()
            .cpu_budget(usize::MAX)
            .build()
            .is_err()
    );
    assert!(Builder::new_multi_thread().busy_target(0).build().is_err());
    assert!(
        Builder::new_multi_thread()
            .busy_target(101)
            .build()
            .is_err()
    );
    assert!(
        Builder::new_multi_thread()
            .check_interval(Duration::ZERO)
            .build()
            .is_err()
    );
    assert!(
        Builder::new_multi_thread()
            .overload_threshold(1)
            .build()
            .is_err()
    );
}

#[test]
fn nested_spawns_joins_and_self_wakes_keep_the_owner() {
    let rt = Builder::new_multi_thread()
        .worker_threads(3)
        .stall_threshold(LIMIT)
        .queue_delay(LIMIT)
        .build()
        .unwrap();
    let answer = rt.block_on(async {
        assert_eq!(worker_id(), None);
        let root = spawn(async {
            let owner = worker_id().unwrap();
            for i in 0..300 {
                let child = Handle::current().spawn(async move {
                    assert_eq!(worker_id(), Some(owner));
                    yield_now().await;
                    let grandchild = spawn(async move {
                        assert_eq!(worker_id(), Some(owner));
                        i + 1
                    });
                    grandchild.await.unwrap()
                });
                assert_eq!(child.await.unwrap(), i + 1);
                assert_eq!(worker_id(), Some(owner));
            }
            owner
        });
        root.await.unwrap()
    });
    assert_eq!(answer, 0);
    let m = rt.metrics();
    assert_eq!(m.moves(), 0);
    assert_eq!(m.live, 0);
    assert_eq!((m.spawns, m.nested_spawns), (601, 600));
    assert_eq!(m.polls, 1501);
}

#[test]
fn external_wake_returns_to_its_owner_even_from_another_runtime() {
    let a = runtime(2);
    let b = runtime(1);
    let (sent, got) = mpsc::channel();
    let mut first = true;
    let task = a.spawn(poll_fn(move |cx| {
        if std::mem::take(&mut first) {
            sent.send((thread::current().id(), cx.waker().clone()))
                .unwrap();
            Poll::Pending
        } else {
            Poll::Ready(thread::current().id())
        }
    }));
    let (original, waker) = got.recv_timeout(LIMIT).unwrap();
    until(|| a.metrics().in_poll == 0);
    let stale = waker.clone();
    let a_handle = a.handle().clone();
    let other = b.spawn(async move {
        waker.wake();
        a_handle
            .spawn(async { worker_id().unwrap() })
            .await
            .unwrap()
    });
    assert_eq!(block_on(task).unwrap(), original);
    assert_eq!(block_on(other).unwrap(), 1);
    stale.wake();
    assert_eq!(a.metrics().polls, 3);
}

#[test]
fn wakes_during_a_poll_coalesce_and_never_reenter() {
    let rt = runtime(2);
    let (sent, got) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let mut polls = 0;
    let task = rt.spawn(poll_fn(move |cx| {
        polls += 1;
        if polls == 1 {
            sent.send(cx.waker().clone()).unwrap();
            hold.recv_timeout(LIMIT).unwrap();
            Poll::Pending
        } else {
            Poll::Ready(polls)
        }
    }));
    let waker = got.recv_timeout(LIMIT).unwrap();
    thread::scope(|scope| {
        for _ in 0..4 {
            scope.spawn(|| {
                for _ in 0..1_000 {
                    waker.wake_by_ref();
                }
            });
        }
    });
    assert_eq!(rt.metrics().polls, 1);
    release.send(()).unwrap();
    assert_eq!(block_on(task).unwrap(), 2);
    assert_eq!(rt.metrics().polls, 2);
}

#[test]
fn cancel_an_idle_future_and_a_detached_task() {
    let rt = runtime(1);
    let (entered, got) = mpsc::channel();
    let task = rt.spawn(async move {
        entered.send(()).unwrap();
        pending::<usize>().await
    });
    got.recv_timeout(LIMIT).unwrap();
    until(|| rt.metrics().in_poll == 0);
    assert_eq!(rt.metrics().live, 1);
    let abort = task.abort_handle();
    abort.abort();
    abort.abort();
    assert!(block_on(task).unwrap_err().is_cancelled());
    assert!(abort.is_finished());
    let detached = rt.spawn(pending::<()>());
    let abort = detached.abort_handle();
    drop(detached);
    abort.abort();
    until(|| abort.is_finished());
    assert_eq!(rt.metrics().live, 0);
}

struct CountDrop(Arc<AtomicUsize>);
impl Drop for CountDrop {
    fn drop(&mut self) {
        self.0.fetch_add(1, SeqCst);
    }
}

#[test]
fn shutdown_cancels_suspended_tasks_and_invalidates_stale_handles() {
    let rt = runtime(2);
    let handle = rt.handle().clone();
    let drops = Arc::new(AtomicUsize::new(0));
    let (sent, got) = mpsc::channel();
    let counted = CountDrop(drops.clone());
    let task = rt.spawn(poll_fn(move |cx| {
        let _hold = &counted;
        sent.send(cx.waker().clone()).unwrap();
        Poll::<()>::Pending
    }));
    let stale = got.recv_timeout(LIMIT).unwrap();
    let d = CountDrop(drops.clone());
    drop(rt.spawn(async move {
        let _d = d;
        pending::<()>().await
    }));
    drop(rt);
    assert!(block_on(task).unwrap_err().is_cancelled());
    assert_eq!(drops.load(SeqCst), 2);
    assert_eq!(handle.metrics().live, 0);
    stale.wake_by_ref();
    assert!(
        block_on(handle.spawn(async { 17 }))
            .unwrap_err()
            .is_cancelled()
    );
}

#[test]
fn shutdown_while_a_poll_is_running_defers_its_destruction() {
    let rt = runtime(1);
    let (entered, got) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let drops = Arc::new(AtomicUsize::new(0));
    let counted = CountDrop(drops.clone());
    let task = rt.spawn(poll_fn(move |cx| {
        let _hold = &counted;
        entered.send(cx.waker().clone()).unwrap();
        hold.recv_timeout(LIMIT).unwrap();
        Poll::<()>::Pending
    }));
    let waker = got.recv_timeout(LIMIT).unwrap();
    waker.wake_by_ref();
    rt.shutdown_background();
    assert_eq!(drops.load(SeqCst), 0);
    assert!(!task.is_finished());
    release.send(()).unwrap();
    assert!(block_on(task).unwrap_err().is_cancelled());
    assert_eq!(drops.load(SeqCst), 1);
    waker.wake();
}

#[test]
fn dropping_runtime_on_its_own_worker_does_not_join_itself() {
    let rt = runtime(1);
    let h = rt.handle().clone();
    let (sent, got) = mpsc::channel();
    let task = h.spawn(async move {
        drop(rt);
        sent.send(19).unwrap();
        23
    });
    assert_eq!(got.recv_timeout(LIMIT).unwrap(), 19);
    assert_eq!(block_on(task).unwrap(), 23);
}

#[test]
fn panics_in_poll_drop_and_detached_output_do_not_take_out_the_worker() {
    struct Bomb;
    impl Drop for Bomb {
        fn drop(&mut self) {
            panic!("drop");
        }
    }
    let rt = runtime(1);
    let failed = rt.spawn(async {
        panic!("poll");
    });
    let err = block_on(failed).unwrap_err();
    assert!(err.is_panic());
    assert_eq!(*err.into_panic().downcast::<&str>().unwrap(), "poll");
    let future = rt.spawn(async {
        let _b = Bomb;
        pending::<()>().await
    });
    until(|| rt.metrics().polls >= 2 && rt.metrics().in_poll == 0);
    future.abort();
    assert!(block_on(future).unwrap_err().is_panic());
    drop(rt.spawn(async { Bomb }));
    assert_eq!(block_on(rt.spawn(async { 42 })).unwrap(), 42);
    assert_eq!(rt.metrics().live, 0);
}

#[test]
fn panicking_root_restores_context_and_nested_block_on_is_rejected() {
    let rt = runtime(1);
    assert!(
        catch_unwind(AssertUnwindSafe(|| {
            rt.block_on(async { panic!("root") });
        }))
        .is_err()
    );
    assert!(Handle::try_current().is_err());
    let nested = rt.spawn(async { Handle::current().block_on(async {}) });
    assert!(block_on(nested).unwrap_err().is_panic());
    let text = String::from("borrowed");
    assert_eq!(rt.block_on(async { std::rc::Rc::new(&text).len() }), 8);
}

#[test]
fn a_joiner_can_replace_its_waker_without_losing_completion() {
    struct Record(Mutex<Vec<usize>>, usize);
    impl Wake for Record {
        fn wake(self: Arc<Self>) {
            self.0.lock().unwrap().push(self.1);
        }
    }
    let rt = runtime(1);
    let (release, wait) = mpsc::channel();
    let mut handle = std::pin::pin!(rt.spawn(async move { wait.recv_timeout(LIMIT).unwrap() }));
    let first = Arc::new(Record(Mutex::new(Vec::new()), 1));
    let second = Arc::new(Record(Mutex::new(Vec::new()), 2));
    for w in [&first, &second] {
        let waker = Waker::from(w.clone());
        assert!(
            handle
                .as_mut()
                .poll(&mut Context::from_waker(&waker))
                .is_pending()
        );
    }
    release.send(12).unwrap();
    until(|| !second.0.lock().unwrap().is_empty());
    assert!(first.0.lock().unwrap().is_empty());
    assert_eq!(block_on(handle).unwrap(), 12);
}

#[test]
fn fifo_gets_a_turn_during_a_hot_chain() {
    let rt = runtime(1);
    let (started, got) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let count = Arc::new(AtomicUsize::new(0));
    let running = count.clone();
    let chain = rt.spawn(async move {
        started.send(()).unwrap();
        wait.recv_timeout(LIMIT).unwrap();
        for _ in 0..100 {
            spawn(async {}).await.unwrap();
            running.fetch_add(1, SeqCst);
        }
    });
    got.recv_timeout(LIMIT).unwrap();
    let older = rt.spawn(async move { count.load(SeqCst) });
    release.send(()).unwrap();
    assert!(block_on(older).unwrap() < 3);
    block_on(chain).unwrap();
}

#[test]
fn pinned_future_keeps_its_address_across_borrowed_and_owned_wakes() {
    use std::{cell::Cell, marker::PhantomPinned, pin::Pin};

    struct Pinned {
        address: Cell<usize>,
        polls: Cell<u8>,
        send: mpsc::Sender<Waker>,
        dropped: mpsc::Sender<bool>,
        _pin: PhantomPinned,
    }
    impl Future for Pinned {
        type Output = ();
        fn poll(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<()> {
            let this = self.as_ref().get_ref();
            let address = std::ptr::from_ref(this).addr();
            let waker = cx.waker();
            let poll = this.polls.get();
            this.polls.set(poll + 1);
            if poll == 0 {
                this.address.set(address);
                // Exercise the original borrowed waker from a scoped thread.
                thread::scope(|scope| {
                    scope.spawn(|| waker.wake_by_ref());
                });
                return Poll::Pending;
            }
            assert_eq!(address, this.address.get());
            if poll == 1 {
                this.send.send(waker.clone()).unwrap();
                return Poll::Pending;
            }
            Poll::Ready(())
        }
    }
    impl Drop for Pinned {
        fn drop(&mut self) {
            let same = self.address.get() == std::ptr::from_ref(self).addr();
            self.dropped.send(same).unwrap();
        }
    }

    for cancel in [false, true] {
        let rt = runtime(1);
        let (send, got) = mpsc::channel();
        let (dropped, check) = mpsc::channel();
        let task = rt.spawn(Pinned {
            address: Cell::new(0),
            polls: Cell::new(0),
            send,
            dropped,
            _pin: PhantomPinned,
        });
        let waker = got.recv_timeout(LIMIT).unwrap();
        until(|| rt.metrics().in_poll == 0);
        if cancel {
            task.abort();
            assert!(block_on(task).unwrap_err().is_cancelled());
        } else {
            waker.wake_by_ref();
            block_on(task).unwrap();
        }
        assert!(check.recv_timeout(LIMIT).unwrap());
        drop(rt);
        waker.wake();
    }
}

#[test]
fn racing_join_registration_abort_and_detach_dispose_each_value_once() {
    struct Signal {
        tx: mpsc::Sender<()>,
        _drop: CountDrop,
    }
    impl Wake for Signal {
        fn wake(self: Arc<Self>) {
            let _ = self.tx.send(());
        }
    }
    let rt = runtime(2);
    let drops = Arc::new(AtomicUsize::new(0));
    const N: usize = 512;
    for i in 0..N {
        let output = CountDrop(drops.clone());
        let (release, wait) = mpsc::channel();
        let mut task = rt.spawn(async move {
            wait.recv_timeout(LIMIT).unwrap();
            output
        });
        let abort = task.abort_handle();
        let (tx, rx) = mpsc::channel();
        let waker = Waker::from(Arc::new(Signal {
            tx,
            _drop: CountDrop(drops.clone()),
        }));
        let mut task = std::pin::Pin::new(&mut task);
        assert!(
            task.as_mut()
                .poll(&mut Context::from_waker(Waker::noop()))
                .is_pending()
        );
        release.send(()).unwrap();
        if i % 3 == 0 {
            abort.abort();
        }
        let result = task.as_mut().poll(&mut Context::from_waker(&waker));
        if result.is_pending() && i % 2 == 0 {
            rx.recv_timeout(LIMIT).unwrap();
            assert!(task.poll(&mut Context::from_waker(&waker)).is_ready());
        }
        // Otherwise drop the pending join while the worker may be finishing.
    }
    drop(rt);
    assert_eq!(drops.load(SeqCst), 2 * N);
}

#[test]
fn replacing_a_waiter_can_complete_the_task_reentrantly() {
    struct CancelOnDrop(unslow::task::AbortHandle);
    struct Signal(mpsc::Sender<()>);

    impl Wake for Signal {
        fn wake(self: Arc<Self>) {
            self.0.send(()).unwrap();
        }
    }

    impl Wake for CancelOnDrop {
        fn wake(self: Arc<Self>) {
            self.0.abort();
        }
    }
    impl Drop for CancelOnDrop {
        fn drop(&mut self) {
            self.0.abort();
            until(|| self.0.is_finished());
            panic!("foreign waker destructor");
        }
    }

    let rt = runtime(1);
    let mut task = std::pin::pin!(rt.spawn(pending::<()>()));
    let waker = Waker::from(Arc::new(CancelOnDrop(task.abort_handle())));
    assert!(
        task.as_mut()
            .poll(&mut Context::from_waker(&waker))
            .is_pending()
    );
    drop(waker);

    // Dropping the old waiter triggers completion. Either the replacement
    // was published in time to receive a wake, or we must observe Ready.
    let (tx, rx) = mpsc::channel();
    let next = Waker::from(Arc::new(Signal(tx)));
    let mut result = task.as_mut().poll(&mut Context::from_waker(&next));
    if result.is_pending() {
        rx.recv_timeout(LIMIT).unwrap();
        result = task.poll(&mut Context::from_waker(&next));
    }
    assert!(matches!(result, Poll::Ready(Err(e)) if e.is_cancelled()));
    assert_eq!(block_on(rt.spawn(async { 42 })).unwrap(), 42);
}

#[test]
fn saved_waker_does_not_match_another_task_on_the_same_worker() {
    let rt = runtime(1);
    // Use the same future type so both tasks run through the same poll code.
    let inspect = |saved: Option<Waker>| {
        poll_fn(move |cx| {
            let current = cx.waker();
            let owned = current.clone();
            if let Some(previous) = &saved {
                assert!(!previous.will_wake(current));
                assert!(!previous.will_wake(&owned));
                previous.wake_by_ref();
            }
            Poll::Ready((thread::current().id(), owned))
        })
    };
    let (first, saved) = block_on(rt.spawn(inspect(None))).unwrap();
    let (second, _) = block_on(rt.spawn(inspect(Some(saved)))).unwrap();
    assert_eq!(first, second);
}

#[test]
fn panicking_poll_drops_in_unwind_and_preserves_the_original_error() {
    use std::sync::atomic::{AtomicUsize, Ordering};
    struct Both(std::sync::Arc<AtomicUsize>);
    impl std::future::Future for Both {
        type Output = ();
        fn poll(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<()> {
            panic!("primary poll")
        }
    }
    impl Drop for Both {
        fn drop(&mut self) {
            if std::thread::panicking() {
                self.0.fetch_add(1, Ordering::SeqCst);
            }
            panic!("secondary drop")
        }
    }
    let rt = unslow::Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let drops = std::sync::Arc::new(AtomicUsize::new(0));
    let err = rt.block_on(rt.spawn(Both(drops.clone()))).unwrap_err();
    assert_eq!(
        *err.into_panic().downcast::<&str>().unwrap(),
        "primary poll"
    );
    assert_eq!(drops.load(Ordering::SeqCst), 1);
    assert_eq!(rt.block_on(rt.spawn(async { 37 })).unwrap(), 37);
}
