//! A pending self-wake may enter the FIFO at exactly the hot-turn limit.
//! Check scheduling decisions, with no wall-clock race against a second worker.
use std::future::{Future, poll_fn};
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::task::Poll;
use std::time::Duration;
use unslow::{Builder, Runtime, spawn, yield_now};

async fn after_three_handoffs<T: Send + 'static>(f: impl Future<Output = T> + Send + 'static) -> T {
    spawn(async move { spawn(async move { spawn(f).await.unwrap() }).await.unwrap() })
        .await
        .unwrap()
}

fn check(rt: &Runtime) {
    // The receiver and the parent enter the same owner in FIFO order.
    // The parent descends three times with the receiver already suspended.
    let (send, receive) = tokio::sync::oneshot::channel();
    let receiver = rt.spawn(async move { receive.await.unwrap() });
    let sender = rt.spawn(after_three_handoffs(async move {
        send.send(7).unwrap();
        yield_now().await;
        let replied = receiver.is_finished();
        assert_eq!(receiver.await.unwrap(), 7);
        replied
    }));
    assert!(
        rt.block_on(sender).unwrap(),
        "the yielding sender overtook its only ready receiver"
    );
}

#[test]
fn repeated_handoffs_then_yield_on_a_worker() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    check(&rt);
}

#[test]
fn repeated_handoffs_then_yield_on_a_caller() {
    let rt = Builder::new_current_thread().build().unwrap();
    check(&rt);
}

#[cfg(feature = "tokio")]
#[test]
fn repeated_handoffs_then_yield_on_the_caller_reactor() {
    let rt = Builder::new_current_thread().enable_all().build().unwrap();
    check(&rt);
}

#[test]
fn repeated_handoffs_then_yield_on_a_blocking_replacement() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let (entered, start) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let original = rt.spawn(async move {
        unslow::task::block_in_place(|| {
            entered.send(()).unwrap();
            hold.recv_timeout(Duration::from_secs(5))
        })
    });
    start.recv_timeout(Duration::from_secs(3)).unwrap();
    check(&rt);
    release.send(()).unwrap();
    rt.block_on(original).unwrap().unwrap();
}

#[test]
fn the_existing_fifo_turn_still_precedes_the_hot_peer() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let sender = rt.spawn(after_three_handoffs(async {
        let (tx, rx) = mpsc::channel();
        let first = tx.clone();
        let older = spawn(async move { first.send(1).unwrap() });
        let newer = spawn(async move { tx.send(2).unwrap() });
        yield_now().await;
        let order = rx.try_iter().collect::<Vec<_>>();
        older.await.unwrap();
        newer.await.unwrap();
        order == [1, 2]
    }));
    assert!(rt.block_on(sender).unwrap());
}

struct OnDrop(mpsc::Sender<&'static str>);

impl Drop for OnDrop {
    fn drop(&mut self) {
        let _ = self.0.send("sibling dropped");
    }
}

fn check_older_sibling(cancel: bool) {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let (tx, log) = mpsc::channel();
    let (notify, incoming) = tokio::sync::oneshot::channel();
    let record = tx.clone();
    let receiver = rt.spawn(async move {
        incoming.await.unwrap();
        record.send("receiver").unwrap();
    });
    let sender = rt.spawn(after_three_handoffs(async move {
        let event = OnDrop(tx.clone());
        let record = tx.clone();
        let sibling = spawn(async move {
            record.send("sibling polled").unwrap();
            drop(event);
        });
        // The receiver wake displaces the sibling from hot to FIFO.
        // Aborting a queued task leaves its queue entry for reclamation.
        notify.send(()).unwrap();
        if cancel {
            sibling.abort();
        }
        yield_now().await;
        tx.send("sender").unwrap();
        if cancel {
            assert!(sibling.await.unwrap_err().is_cancelled());
        } else {
            sibling.await.unwrap();
        }
        receiver.await.unwrap();
    }));
    rt.block_on(sender).unwrap();
    let mut expected = vec!["sibling dropped", "receiver", "sender"];
    if !cancel {
        expected.insert(0, "sibling polled");
    }
    assert_eq!(log.try_iter().collect::<Vec<_>>(), expected);
}

#[test]
fn live_sibling_keeps_its_fifo_turn_before_the_receiver_runs() {
    check_older_sibling(false);
}

#[test]
fn cancelled_sibling_gets_dropped_without_a_user_poll_before_the_receiver_runs() {
    check_older_sibling(true);
}

#[test]
fn repeated_peer_wakes_cannot_starve_the_sender() {
    const TURNS: usize = 512;
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let (notify, incoming) = tokio::sync::oneshot::channel();
    let received = Arc::new(AtomicUsize::new(0));
    let count = received.clone();
    let receiver = rt.spawn(async move {
        incoming.await.unwrap();
        poll_fn(|cx| {
            if count.fetch_add(1, SeqCst) + 1 == TURNS {
                return Poll::Ready(());
            }
            // Coalesced in-poll wakes must still put us behind a ready sender.
            cx.waker().wake_by_ref();
            cx.waker().wake_by_ref();
            Poll::Pending
        })
        .await;
    });
    let sender = rt.spawn(after_three_handoffs(async move {
        notify.send(()).unwrap();
        for turn in 1..=TURNS {
            yield_now().await;
            assert_eq!(received.load(SeqCst), turn);
        }
        receiver.await.unwrap();
    }));
    rt.block_on(sender).unwrap();
}
