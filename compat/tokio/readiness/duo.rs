//! Two outside notifications in one held poll. The first task may also
//! be cancelled before or after its ordinary wake, always before the second.
use std::future::{Future, poll_fn};
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::task::{Poll, Waker};
use std::time::Duration;
use tokio::sync::oneshot;
use unslow::{Builder, Runtime, spawn};

const WAIT: Duration = Duration::from_secs(4);

#[derive(Clone, Copy, Debug, PartialEq)]
enum Cancel {
    Never,
    Before,
    After,
}

fn pending(starts: Arc<AtomicUsize>, armed: oneshot::Sender<Waker>) -> impl Future<Output = usize> {
    let mut tx = Some(armed);
    poll_fn(move |cx| match tx.take() {
        Some(tx) => {
            tx.send(cx.waker().clone()).unwrap();
            Poll::Pending
        }
        None => Poll::Ready(starts.load(SeqCst)),
    })
}

fn run(rt: &Runtime, n: usize, last: bool, cancel: Cancel) -> (Option<usize>, usize) {
    let starts = Arc::new(AtomicUsize::new(0));
    let (tx, rx) = oneshot::channel();
    let second = rt.spawn(pending(starts.clone(), tx));
    let b = rt.block_on(rx).unwrap();
    let (arm, armed) = mpsc::sync_channel(0);
    let (release, held) = mpsc::sync_channel(0);
    let parent = rt.spawn(async move {
        // The first observer and then this parent take two direct turns.
        let (tx, rx) = oneshot::channel();
        let first = spawn(pending(starts.clone(), tx));
        let a = rx.await.unwrap();
        let abort = first.abort_handle();
        let mut siblings = Vec::new();
        for i in 1..=n {
            let count = starts.clone();
            siblings.push(spawn(async move {
                count.fetch_add(1, SeqCst);
                i
            }));
        }
        // Turn three. No sibling has run yet. The root submits both
        // notifications before the owner can dequeue either one.
        let lead = spawn(async move {
            arm.send((a, abort)).unwrap();
            held.recv_timeout(WAIT).unwrap();
        });
        if last {
            siblings.swap(0, n - 1);
        }
        let mut total = 0;
        for job in siblings {
            total += job.await.unwrap();
        }
        lead.await.unwrap();
        let a = match (cancel, first.await) {
            (Cancel::Never, Ok(stamp)) => Some(stamp),
            (Cancel::Before | Cancel::After, Err(err)) if err.is_cancelled() => None,
            (_, other) => panic!("first observer {other:?}"),
        };
        assert_eq!(total, n * (n + 1) / 2);
        assert_eq!(starts.load(SeqCst), n);
        (a, second.await.unwrap())
    });

    let (a, abort) = armed.recv_timeout(WAIT).unwrap();
    if cancel == Cancel::Before {
        abort.abort();
    }
    a.wake();
    if cancel == Cancel::After {
        abort.abort();
    }
    b.wake();
    release.send(()).unwrap();
    let count = rt.block_on(parent).unwrap();
    assert_eq!(rt.metrics().live, 0);
    count
}

fn main() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    println!("siblings,last,cancel,first,second,repeats");
    for n in [2, 7, 23, 31, 127, 1023] {
        for last in [false, true] {
            for cancel in [Cancel::Never, Cancel::Before, Cancel::After] {
                let counts = run(&rt, n, last, cancel);
                for _ in 1..100 {
                    assert_eq!(run(&rt, n, last, cancel), counts);
                }
                let first = counts.0.map(|v| v.to_string()).unwrap_or_default();
                println!("{n},{last},{cancel:?},{first},{},100", counts.1);
            }
        }
    }
}
