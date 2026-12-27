//! Force native caller parking with and without the optional Tokio dependency.
use std::future::poll_fn;
use std::sync::{Arc, Mutex, mpsc};
use std::task::{Poll, Waker};
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, Runtime};

const LIMIT: Duration = Duration::from_secs(4);

fn native() -> Builder {
    let b = Builder::new_current_thread();
    #[cfg(feature = "rt")]
    let b = {
        let mut b = b;
        b.separate_driver(true);
        b
    };
    b
}

fn wait_for_park(rt: &Runtime, after: u64) {
    let start = Instant::now();
    while rt.metrics().parks == after {
        assert!(start.elapsed() < LIMIT);
        thread::yield_now();
    }
}

#[test]
fn wake_in_the_final_park_callback_skips_waiting() {
    let slot = Arc::new(Mutex::new(None::<Waker>));
    let copy = slot.clone();
    let caller = thread::current().id();
    let rt = native()
        .on_thread_park(move || {
            if thread::current().id() == caller {
                let waker = copy.lock().unwrap().take().unwrap();
                waker.wake_by_ref();
                waker.wake();
            }
        })
        .build()
        .unwrap();
    let mut first = true;
    rt.block_on(poll_fn(|cx| {
        if std::mem::take(&mut first) {
            *slot.lock().unwrap() = Some(cx.waker().clone());
            Poll::Pending
        } else {
            Poll::Ready(())
        }
    }));
    assert_eq!(rt.metrics().parks, 0);
    assert!(slot.lock().unwrap().is_none());
}

#[test]
fn wake_before_or_after_wait_and_handle_stale_notifications() {
    let rt = native().build().unwrap();
    let (tx, rx) = mpsc::channel::<(Waker, u64)>();
    thread::scope(|s| {
        let rt = &rt;
        s.spawn(move || {
            let mut old: Option<Waker> = None;
            for i in 0..256 {
                let (waker, parks) = rx.recv_timeout(LIMIT).unwrap();
                if i % 2 == 0 {
                    wait_for_park(rt, parks);
                }
                if let Some(previous) = old.replace(waker.clone()) {
                    previous.wake();
                }
                waker.wake_by_ref();
                waker.wake();
            }
        });
        for _ in 0..256 {
            let mut first = true;
            rt.block_on(poll_fn(|cx| {
                if std::mem::take(&mut first) {
                    tx.send((cx.waker().clone(), rt.metrics().parks)).unwrap();
                    Poll::Pending
                } else {
                    Poll::Ready(())
                }
            }));
        }
    });
}

#[test]
fn wake_other_parked_roots_while_the_driver_runs_local_work() {
    let rt = native().build().unwrap();
    let (tx, rx) = mpsc::channel();
    let (driver_tx, driver_rx) = mpsc::channel();
    let (done, waits) = mpsc::channel();
    thread::scope(|scope| {
        // Keep the driving right until all other callers have returned.
        let rt = &rt;
        scope.spawn(move || {
            let mut first = true;
            rt.block_on(poll_fn(|cx| {
                if std::mem::take(&mut first) {
                    driver_tx.send(cx.waker().clone()).unwrap();
                    Poll::Pending
                } else {
                    Poll::Ready(())
                }
            }));
        });
        let driver = driver_rx.recv_timeout(LIMIT).unwrap();
        wait_for_park(rt, 0);
        for i in 0..4 {
            let tx = tx.clone();
            let done = done.clone();
            scope.spawn(move || {
                let mut first = true;
                rt.block_on(poll_fn(|cx| {
                    if std::mem::take(&mut first) {
                        tx.send((i, cx.waker().clone())).unwrap();
                        Poll::Pending
                    } else {
                        Poll::Ready(())
                    }
                }));
                done.send(i).unwrap();
            });
        }
        let mut roots: Vec<_> = (0..4).map(|_| rx.recv_timeout(LIMIT).unwrap()).collect();
        roots.sort_by_key(|(i, _)| *i);
        // A queued child wakes a different root. A broadcast must never
        // make a waiter poll its own future without a matching wake.
        for (i, waker) in roots.into_iter().rev() {
            let child = rt.spawn(async move {
                for _ in 0..32 {
                    unslow::yield_now().await;
                }
                waker.wake();
            });
            assert_eq!(waits.recv_timeout(LIMIT).unwrap(), i);
            unslow::block_on(child).unwrap();
        }
        driver.wake();
    });
}
