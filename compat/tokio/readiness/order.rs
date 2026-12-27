//! A dormant task is notified while one other poll holds its owner. Count
//! siblings started before the next poll, without timing or a live reactor.
use std::future::poll_fn;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::task::{Poll, Waker};
use std::time::Duration;
use tokio::sync::oneshot;
use unslow::{Builder, Runtime, spawn};

const WAIT: Duration = Duration::from_secs(4);

#[derive(Clone, Copy, Debug)]
enum When {
    // Notify while the third hot turn is in progress.
    Early,
    // Notify after the first older ordinary poll has already started.
    Middle,
    // Notify early, then wake on a different completion.
    Last,
    // Exercise the same order with an owned wake, or after cancellation.
    Owned,
    Cancel,
    // The caller is another poll on the same worker.
    Local,
    // A child of a running task arrives after the notification.
    Spawn,
}

fn notify(waker: Waker, when: When) {
    if matches!(when, When::Owned) {
        waker.wake();
    } else {
        for _ in 0..3 {
            waker.wake_by_ref();
        }
    }
}

fn once(rt: &Runtime, n: usize, when: When) -> (usize, usize) {
    let (post, ready) = mpsc::sync_channel::<Waker>(0);
    let (resume, stop) = mpsc::sync_channel(0);
    let (armed, waiting) = oneshot::channel();
    let starts = Arc::new(AtomicUsize::new(0));
    let marked = starts.clone();
    let job = rt.spawn(async move {
        let mut tx = Some(armed);
        let observer = spawn(poll_fn(move |cx| {
            if let Some(tx) = tx.take() {
                tx.send(cx.waker().clone()).unwrap();
                Poll::Pending
            } else {
                Poll::Ready(marked.load(SeqCst))
            }
        }));
        let key = waiting.await.unwrap();
        let mut gate = Some((key, post, stop));
        let mut work = Vec::new();
        for i in 0..=n {
            let go = (i == if matches!(when, When::Middle) { 0 } else { n })
                .then(|| gate.take().unwrap());
            let started = starts.clone();
            work.push(spawn(async move {
                let mut nested = None;
                if i < n {
                    started.fetch_add(1, SeqCst);
                }
                if let Some((key, tx, rx)) = go {
                    if matches!(when, When::Local) {
                        notify(key, when);
                    } else {
                        tx.send(key).unwrap();
                        rx.recv_timeout(WAIT).unwrap();
                    }
                    if matches!(when, When::Spawn) {
                        nested = Some(spawn(async {}));
                    }
                }
                (i + 1, nested)
            }));
        }
        if matches!(when, When::Cancel) {
            work[0].abort();
        }
        if matches!(when, When::Last) {
            work.swap(0, n - 1);
        }
        let mut extra = None;
        let mut total = 0;
        for (i, j) in work.into_iter().enumerate() {
            let value = j.await;
            if matches!(when, When::Cancel) && i == 0 {
                assert!(value.is_err_and(|e| e.is_cancelled()));
            } else {
                let (v, nested) = value.unwrap();
                total += v;
                if nested.is_some() {
                    extra = nested;
                }
            }
        }
        let count = observer.await.unwrap();
        if let Some(j) = extra {
            j.await.unwrap();
        }
        let cancel = usize::from(matches!(when, When::Cancel));
        assert_eq!(starts.load(SeqCst), n - cancel);
        assert_eq!(total, (n + 1) * (n + 2) / 2 - cancel);
        (count, total)
    });
    if !matches!(when, When::Local) {
        let key = ready.recv_timeout(WAIT).unwrap();
        notify(key, when);
        resume.send(()).unwrap();
    }
    let result = rt.block_on(job).unwrap();
    assert_eq!(rt.metrics().live, 0);
    result
}

fn main() {
    let mut builder = Builder::new_multi_thread();
    builder.worker_threads(1);
    let rt = builder.build().unwrap();
    println!("siblings,when,starts,answer,repeats");
    for n in [2, 7, 23, 31, 127, 1023] {
        for when in [
            When::Early,
            When::Middle,
            When::Last,
            When::Owned,
            When::Cancel,
            When::Local,
            When::Spawn,
        ] {
            let (starts, answer) = once(&rt, n, when);
            for _ in 1..100 {
                assert_eq!(once(&rt, n, when), (starts, answer));
            }
            println!("{n},{when:?},{starts},{answer},100");
        }
    }
}
