//! Two application-level changes for a stream with deadlines.
//! The same functions compile with the stock and Unslow dependency aliases.

use std::future::poll_fn;
use std::pin::Pin;
use std::task::Poll;
use tokio::sync::mpsc;
use tokio::time::{sleep_until, Instant, Sleep};

#[derive(Debug, PartialEq, Eq)]
pub struct Deadline;

/// A deadline already reached wins over an available message. If the
/// channel needs to wait, let the timer and receiver share the next wake.
/// This assumes one receiver and the current Tokio time driver.
pub async fn receive_before<T>(
    receiver: &mut mpsc::Receiver<T>,
    deadline: Instant,
) -> Result<Option<T>, Deadline> {
    if Instant::now() >= deadline {
        return Err(Deadline);
    }
    // Keep poll_recv's cooperative budget and cancellation semantics.
    // Try exactly once. A pending poll must not turn into a spin loop.
    let first = poll_fn(|cx| Poll::Ready(receiver.poll_recv(cx))).await;
    if let Poll::Ready(item) = first {
        return Ok(item);
    }
    tokio::select! {
        biased;
        _ = sleep_until(deadline) => Err(Deadline),
        item = receiver.recv() => Ok(item),
    }
}

/// Publish one deadline after examining a whole batch. Only valid if
/// nothing observes or depends on any intermediate reset.
pub fn publish_earliest(timer: Pin<&mut Sleep>, deadlines: impl IntoIterator<Item = Instant>) {
    if let Some(earliest) = deadlines.into_iter().min() {
        timer.reset(earliest);
    }
}

#[cfg(test)]
mod checks {
    use super::*;
    use std::future::Future;
    use std::time::Duration;
    use tokio::time::{sleep, timeout};

    #[tokio::test]
    async fn expired_first_keeps_queued_data() {
        let (tx, mut rx) = mpsc::channel(1);
        tx.try_send(7).unwrap();
        assert_eq!(receive_before(&mut rx, Instant::now()).await, Err(Deadline));
        let due = Instant::now() + Duration::from_secs(3);
        assert_eq!(receive_before(&mut rx, due).await, Ok(Some(7)));
        drop(tx);
        assert_eq!(receive_before(&mut rx, due).await, Ok(None));
    }

    #[tokio::test]
    async fn pending_receiver_observes_arrival_timeout_and_close() {
        let (tx, mut rx) = mpsc::channel(1);
        let soon = Instant::now() + Duration::from_millis(5);
        assert_eq!(receive_before(&mut rx, soon).await, Err(Deadline));
        assert!(Instant::now() >= soon);
        let later = Instant::now() + Duration::from_secs(3);
        let send = async {
            tokio::task::yield_now().await;
            tx.send(11).await.unwrap();
        };
        let (value, ()) = tokio::join!(biased; receive_before(&mut rx, later), send);
        assert_eq!(value, Ok(Some(11)));
        let close = async move {
            tokio::task::yield_now().await;
            drop(tx);
        };
        let (closed, ()) = tokio::join!(biased; receive_before(&mut rx, later), close);
        assert_eq!(closed, Ok(None));
    }

    #[tokio::test]
    async fn dropping_a_pending_read_never_consumes_the_next_item() {
        let (tx, mut rx) = mpsc::channel(1);
        let due = Instant::now() + Duration::from_secs(5);
        {
            let waiting = receive_before(&mut rx, due);
            tokio::pin!(waiting);
            poll_fn(|cx| {
                assert!(waiting.as_mut().poll(cx).is_pending());
                Poll::Ready(())
            })
            .await;
            tx.try_send(19).unwrap();
        }
        assert_eq!(rx.recv().await, Some(19));
    }

    #[tokio::test]
    async fn whole_batch_minimum_handles_non_monotonic_order_and_empty_input() {
        let timer = sleep(Duration::from_secs(3));
        tokio::pin!(timer);
        let original = timer.deadline();
        publish_earliest(timer.as_mut(), []);
        assert_eq!(timer.deadline(), original);
        let soon = Instant::now() + Duration::from_millis(5);
        publish_earliest(timer.as_mut(), [original, soon, soon, original]);
        assert_eq!(timer.deadline(), soon);
        timeout(Duration::from_secs(2), timer.as_mut())
            .await
            .unwrap();
        assert!(Instant::now() >= soon);
    }
}
