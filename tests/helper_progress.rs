//! Exercise explicit replacements without relying on periodic stall detection.

use std::future::poll_fn;
use std::sync::mpsc;
use std::task::Poll;
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, Handle, JoinHandle, Runtime, block_on, task::block_in_place, yield_now};

const LIMIT: Duration = Duration::from_secs(3);

fn pool(workers: usize) -> Runtime {
    Builder::new_multi_thread()
        .cpu_budget(1)
        .worker_threads(workers)
        .stall_threshold(10 * LIMIT)
        .build()
        .unwrap()
}

fn until(mut ready: impl FnMut() -> bool) {
    let deadline = Instant::now() + LIMIT;
    while !ready() {
        assert!(Instant::now() < deadline, "no progress");
        thread::yield_now();
    }
}

fn hold(handle: &Handle) -> (mpsc::Sender<()>, JoinHandle<()>) {
    let (entered, started) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let job = handle.spawn(async move {
        block_in_place(|| {
            block_in_place(|| {
                entered.send(()).unwrap();
                wait.recv_timeout(5 * LIMIT).unwrap();
            });
        });
    });
    started.recv_timeout(LIMIT).unwrap();
    (release, job)
}

#[test]
fn external_arrivals_rearm_an_idle_helper_under_nested_holds() {
    let rt = pool(1);
    for _ in 0..4 {
        let (outer, first) = hold(rt.handle());
        let (inner, second) = hold(rt.handle());
        // A nested scope on one thread must not count as a second loan.
        assert_eq!(rt.metrics().replacement_threads, 2);
        for _ in 0..16 {
            let parks = rt.metrics().parks;
            let task = rt.spawn(async {
                yield_now().await;
                42
            });
            // The driver and first helper are still held. Wait for the
            // second helper to park again before each new inbox submission.
            until(|| task.is_finished() && rt.metrics().parks > parks);
            assert_eq!(block_on(task).unwrap(), 42);
        }
        outer.send(()).unwrap();
        until(|| first.is_finished());
        block_on(first).unwrap();
        inner.send(()).unwrap();
        until(|| second.is_finished() && rt.metrics().in_poll == 0);
        block_on(second).unwrap();
    }
    assert_eq!(rt.metrics().live, 0);
}

#[test]
fn superseded_driver_reentering_in_the_same_poll_does_not_lend_twice() {
    let rt = pool(2);
    let (entered, started) = mpsc::channel();
    let (resume, wait) = mpsc::channel();
    let original = rt.spawn(async move {
        for _ in 0..2 {
            block_in_place(|| {
                entered.send(()).unwrap();
                wait.recv_timeout(5 * LIMIT).unwrap();
            });
        }
        yield_now().await;
    });
    started.recv_timeout(LIMIT).unwrap();
    // The configured reserve now drives the lane. Hold it too, so its
    // replacement is the only thread that can accept an external root.
    let (release, reserve) = hold(rt.handle());
    resume.send(()).unwrap();
    started.recv_timeout(LIMIT).unwrap();
    let root = rt.spawn(async { 42 });
    until(|| root.is_finished());
    assert_eq!(block_on(root).unwrap(), 42);
    assert_eq!(rt.metrics().replacement_threads, 1);
    resume.send(()).unwrap();
    until(|| original.is_finished());
    block_on(original).unwrap();
    release.send(()).unwrap();
    until(|| reserve.is_finished());
    block_on(reserve).unwrap();
}

#[test]
fn close_cancels_a_self_woken_helper_and_prevents_a_late_loan() {
    let rt = pool(1);
    let handle = rt.handle().clone();
    let (release, owner) = hold(&handle);
    let (entered, started) = mpsc::channel();
    let (resume, wait) = mpsc::channel();
    let (late, ran) = mpsc::channel();
    let helper = rt.spawn(poll_fn(move |cx| {
        cx.waker().wake_by_ref();
        block_in_place(|| {
            entered.send(()).unwrap();
            wait.recv_timeout(3 * LIMIT).unwrap();
        });
        // A fresh blocking section in the same poll after close. The
        // closure still runs, but cannot restart the replacement pool.
        block_in_place(|| late.send(()).unwrap());
        Poll::<()>::Pending
    }));
    started.recv_timeout(LIMIT).unwrap();
    rt.shutdown_background();
    assert!(!helper.is_finished());
    resume.send(()).unwrap();
    ran.recv_timeout(LIMIT).unwrap();
    until(|| helper.is_finished());
    assert!(block_on(helper).unwrap_err().is_cancelled());
    release.send(()).unwrap();
    until(|| owner.is_finished() && handle.metrics().in_poll == 0);
    block_on(owner).unwrap();
    let m = handle.metrics();
    assert_eq!((m.live, m.queued, m.replacement_threads), (0, 0, 0));
}

#[test]
fn timed_shutdown_from_a_blocking_helper_cannot_wait_for_itself() {
    let rt = pool(1);
    let handle = rt.handle().clone();
    let (release, owner) = hold(&handle);
    let (entered, started) = mpsc::channel();
    let (close, wait) = mpsc::channel();
    let (returned, resumed) = mpsc::channel();
    let helper = handle.spawn(async move {
        // The permit to reenter block_on must not hide the fact that this
        // thread is itself among the replacements shutdown would join.
        block_in_place(|| {
            entered.send(()).unwrap();
            wait.recv_timeout(3 * LIMIT).unwrap();
            rt.shutdown_timeout(2 * LIMIT);
        });
        let _ = returned.send(());
    });
    started.recv_timeout(LIMIT).unwrap();
    // Leave no other task that shutdown could legitimately be waiting for.
    release.send(()).unwrap();
    until(|| owner.is_finished() && handle.metrics().in_poll == 1);
    block_on(owner).unwrap();
    close.send(()).unwrap();
    resumed
        .recv_timeout(LIMIT)
        .expect("shutdown waited for the calling replacement");
    until(|| helper.is_finished());
    block_on(helper).unwrap();
}

#[cfg(feature = "tokio")]
#[test]
fn local_set_rejects_blocking_during_poll_and_teardown_even_without_drivers() {
    use ::tokio as stock;
    use std::cell::Cell;
    use std::rc::Rc;

    macro_rules! observe {
        ($api:ident, $rt:expr) => {{
            use $api::task;

            fn rejected() -> bool {
                std::panic::catch_unwind(|| task::block_in_place(|| ())).is_err()
            }

            struct OnDrop(Rc<Cell<bool>>);
            impl Drop for OnDrop {
                fn drop(&mut self) {
                    self.0.set(rejected());
                }
            }

            $rt.block_on(async {
                let set = task::LocalSet::new();
                let root = set.run_until(async { rejected() }).await;
                let job = set.spawn_local(async { rejected() });
                set.await;
                let local = job.await.unwrap();

                // Cancelling an unpolled local task runs user code too.
                let set = task::LocalSet::new();
                let dropped = Rc::new(Cell::new(false));
                let guard = OnDrop(dropped.clone());
                drop(set.spawn_local(async move { drop(guard) }));
                drop(set);
                assert!(!rejected(), "local restriction escaped its scope");
                (root, local, dropped.get())
            })
        }};
    }

    let reference = stock::runtime::Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let expected = observe!(stock, reference);
    assert_eq!(expected, (true, true, true));
    let enabled = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    assert_eq!(observe!(unslow, enabled), expected);
    assert_eq!(observe!(unslow, pool(1)), expected);
}

#[cfg(feature = "tokio")]
#[test]
fn external_calls_honor_the_enclosing_tokio_context() {
    let rt = tokio::runtime::Builder::new_current_thread()
        .build()
        .unwrap();
    let entered = pool(1);
    rt.block_on(async {
        assert!(std::panic::catch_unwind(|| block_in_place(|| ())).is_err());
        let _scope = entered.enter();
        assert!(std::panic::catch_unwind(|| block_in_place(|| ())).is_err());
    });
    assert_eq!(block_in_place(|| 42), 42);
}

#[test]
fn timed_shutdown_from_original_worker_in_blocking_section_returns() {
    let rt = pool(1);
    let handle = rt.handle().clone();
    let (returned, resumed) = mpsc::channel();
    let worker = handle.spawn(async move {
        block_in_place(|| rt.shutdown_timeout(2 * LIMIT));
        returned.send(()).unwrap();
    });
    resumed
        .recv_timeout(LIMIT)
        .expect("worker waited for itself");
    block_on(worker).unwrap();
}
