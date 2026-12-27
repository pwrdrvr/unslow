use std::future::{pending, poll_fn};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::pin::{Pin, pin};
use std::sync::{Arc, mpsc};
use std::task::{Context, Poll, RawWakerVTable, Wake, Waker};
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, Runtime, block_on, spawn, task::JoinSet, worker_id};

const LIMIT: Duration = Duration::from_secs(3);

fn runtime() -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap()
}

fn wait_until(mut ready: impl FnMut() -> bool) {
    let deadline = Instant::now() + LIMIT;
    while !ready() {
        assert!(Instant::now() < deadline, "no progress");
        thread::yield_now();
    }
}

#[test]
fn a_failed_waiter_clone_leaves_the_result_joinable() {
    static VTABLE: RawWakerVTable =
        RawWakerVTable::new(|_| panic!("clone failed"), |_| {}, |_| {}, |_| {});
    // SAFETY: the callbacks have no state, never dereference the pointer,
    // and can run on any thread. No clone ever returns a raw waker.
    let waker = unsafe { Waker::new(std::ptr::null(), &VTABLE) };
    let mut cx = Context::from_waker(&waker);
    let rt = runtime();
    let mut job = rt.spawn(pending::<()>());
    let mut set = JoinSet::new();
    set.spawn_on(pending::<()>(), rt.handle());

    // Exercise WAITING -> OPEN for a handle with an existing waiter, then
    // unwind before the replacement can publish WAITING again.
    let mut old = Context::from_waker(Waker::noop());
    assert!(Pin::new(&mut job).poll(&mut old).is_pending());
    assert!(catch_unwind(AssertUnwindSafe(|| Pin::new(&mut job).poll(&mut cx))).is_err());
    assert!(catch_unwind(AssertUnwindSafe(|| set.poll_join_next(&mut cx))).is_err());
    drop(rt);
    assert!(block_on(job).unwrap_err().is_cancelled());
    assert!(set.try_join_next().unwrap().unwrap_err().is_cancelled());
    assert!(set.is_empty());
}

#[test]
fn replacing_a_cancelled_join_next_waiter_can_complete_the_set_reentrantly() {
    struct CloseOnDrop(Option<Runtime>);
    impl Wake for CloseOnDrop {
        fn wake(self: Arc<Self>) {
            drop(self);
        }
    }
    impl Drop for CloseOnDrop {
        fn drop(&mut self) {
            drop(self.0.take());
            panic!("old waiter destructor");
        }
    }
    struct Signal(mpsc::Sender<()>);
    impl Wake for Signal {
        fn wake(self: Arc<Self>) {
            self.0.send(()).unwrap();
            panic!("replacement wake");
        }
    }

    let rt = runtime();
    let mut set = JoinSet::new();
    set.spawn_on(pending::<()>(), rt.handle());
    {
        let old = Waker::from(Arc::new(CloseOnDrop(Some(rt))));
        let mut next = pin!(set.join_next());
        assert!(
            next.as_mut()
                .poll(&mut Context::from_waker(&old))
                .is_pending()
        );
    }
    assert_eq!(set.len(), 1);
    // The old waiter is the last owner of the runtime. Its destructor
    // calls back into this completion queue while we replace the waiter.
    let (send, woke) = mpsc::channel();
    let new = Waker::from(Arc::new(Signal(send)));
    let mut cx = Context::from_waker(&new);
    let result = match set.poll_join_next(&mut cx) {
        Poll::Pending => {
            woke.recv_timeout(LIMIT).unwrap();
            set.try_join_next()
        }
        Poll::Ready(value) => value,
    };
    assert!(result.unwrap().unwrap_err().is_cancelled());
    assert!(set.is_empty());
    assert!(set.try_join_next().is_none());
}

#[test]
fn join_set_disposition_during_a_self_woken_first_poll() {
    #[derive(Clone, Copy, Debug, PartialEq)]
    enum End {
        Abort,
        Detach,
        Drop,
        Shutdown,
    }
    for end in [End::Abort, End::Detach, End::Drop, End::Shutdown] {
        let rt = runtime();
        let handle = rt.handle().clone();
        let (entered, started) = mpsc::channel();
        let (resume, hold) = mpsc::channel();
        let (repoll, repolled) = mpsc::channel();
        let mut first = true;
        let mut set = JoinSet::new();
        let job = set.spawn_on(
            poll_fn(move |cx| {
                if std::mem::take(&mut first) {
                    cx.waker().wake_by_ref();
                    entered.send(cx.waker().clone()).unwrap();
                    hold.recv_timeout(2 * LIMIT).unwrap();
                    Poll::Pending
                } else {
                    repoll.send(()).unwrap();
                    Poll::Ready(1)
                }
            }),
            &handle,
        );
        let stale = started.recv_timeout(LIMIT).unwrap();
        {
            let mut next = pin!(set.join_next());
            assert!(
                next.as_mut()
                    .poll(&mut Context::from_waker(Waker::noop()))
                    .is_pending()
            );
        }
        // The worker still owns the poll right. Neither the registry nor
        // the queue contains this task, despite the outstanding wake.
        match end {
            End::Abort => set.abort_all(),
            End::Detach => set.detach_all(),
            End::Drop => drop(std::mem::take(&mut set)),
            End::Shutdown => rt.shutdown_background(),
        }
        assert!(!job.is_finished());
        if set.is_empty() {
            set.spawn_on(async { 2 }, &handle);
        }
        resume.send(()).unwrap();
        let mut joined = None;
        wait_until(|| {
            joined = set.try_join_next();
            joined.is_some()
        });
        wait_until(|| job.is_finished());
        stale.wake();
        let result = joined.unwrap();
        match end {
            End::Abort | End::Shutdown => assert!(result.unwrap_err().is_cancelled()),
            End::Detach | End::Drop => assert_eq!(result.unwrap(), 2),
        }
        assert!(set.is_empty());
        assert!(set.try_join_next().is_none());
        assert_eq!(repolled.try_recv().is_ok(), end == End::Detach, "{end:?}");
        assert_eq!(handle.metrics().live, 0);
    }
}

#[test]
fn a_superseded_worker_can_wake_the_now_idle_reserve() {
    let rt = Builder::new_multi_thread()
        .cpu_budget(1)
        .threads_per_cpu(2)
        .build()
        .unwrap();
    let (ready, child) = mpsc::channel();
    let (resume, hold) = mpsc::channel();
    let (sent, observed) = mpsc::channel();
    let mut start = Some(ready);
    let mut second = true;
    let task = rt.spawn(poll_fn(move |cx| {
        if let Some(tx) = start.take() {
            let driver = worker_id();
            drop(spawn(
                async move { tx.send((driver, worker_id())).unwrap() },
            ));
            cx.waker().wake_by_ref();
            hold.recv_timeout(2 * LIMIT).unwrap();
            return Poll::Pending;
        }
        if std::mem::take(&mut second) {
            sent.send((worker_id(), cx.waker().clone())).unwrap();
            Poll::Pending
        } else {
            Poll::Ready(worker_id())
        }
    }));
    let (driver, reserve) = child.recv_timeout(LIMIT).unwrap();
    assert_ne!(driver, reserve);
    wait_until(|| rt.metrics().in_poll == 1);
    resume.send(()).unwrap();
    let (next, wake) = observed.recv_timeout(LIMIT).unwrap();
    assert_eq!(next, reserve);
    wait_until(|| rt.metrics().in_poll == 0);
    wake.wake();
    wait_until(|| task.is_finished() && rt.metrics().in_poll == 0);
    assert_eq!(block_on(task).unwrap(), reserve);
    let root = rt.spawn(async { worker_id() });
    wait_until(|| root.is_finished());
    assert_eq!(block_on(root).unwrap(), reserve);
}

#[test]
fn join_signals_isolate_a_panicking_wake_followed_by_a_panicking_drop() {
    use std::sync::atomic::{AtomicUsize, Ordering};
    struct Both(Arc<AtomicUsize>);
    impl Wake for Both {
        fn wake(self: Arc<Self>) {
            self.wake_by_ref();
        }
        fn wake_by_ref(self: &Arc<Self>) {
            self.0.fetch_add(1, Ordering::SeqCst);
            panic!("wake failed");
        }
    }
    impl Drop for Both {
        fn drop(&mut self) {
            self.0.fetch_add(1, Ordering::SeqCst);
            panic!("last waker dropped");
        }
    }
    let rt = unslow::Builder::new_current_thread().build().unwrap();
    for set in [false, true] {
        let steps = Arc::new(AtomicUsize::new(0));
        let w = Waker::from(Arc::new(Both(steps.clone())));
        if set {
            let mut jobs = JoinSet::new();
            jobs.spawn_on(async { 1 }, rt.handle());
            assert!(
                jobs.poll_join_next(&mut Context::from_waker(&w))
                    .is_pending()
            );
            drop(w);
            rt.block_on(unslow::yield_now());
            assert_eq!(rt.block_on(jobs.join_next()).unwrap().unwrap(), 1);
        } else {
            let mut job = rt.spawn(async { 2 });
            assert!(
                Pin::new(&mut job)
                    .poll(&mut Context::from_waker(&w))
                    .is_pending()
            );
            drop(w);
            rt.block_on(unslow::yield_now());
            assert_eq!(rt.block_on(job).unwrap(), 2);
        }
        assert_eq!(steps.load(Ordering::SeqCst), 2);
        assert_eq!(rt.block_on(rt.spawn(async { 3 })).unwrap(), 3);
    }
}
