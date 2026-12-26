// Adapted from Tokio rt_threaded.rs at dea7a470b6.
// Copyright (c) Tokio Contributors. See ../../licenses/TOKIO-MIT.

use super::tokio;
use std::future::poll_fn;
use std::sync::mpsc;
use std::task::Poll;
use tokio::runtime;

#[test]
fn requeued_parent_progresses_while_lifo_child_blocks() {
    use std::time::Duration;
    const TIMEOUT: Duration = Duration::from_secs(10);

    for fill in [0, 256] {
        let rt = runtime::Builder::new_multi_thread()
            .worker_threads(3)
            .build()
            .unwrap();

        // In the overflow case let both peers resume only once the
        // parent's requeue has pushed it into the injection queue.
        let mut release = Vec::new();
        if fill != 0 {
            for _ in 0..2 {
                let (started, ready) = mpsc::channel();
                let (tx, rx) = mpsc::channel();
                release.push(tx);
                drop(rt.spawn(async move {
                    started.send(()).unwrap();
                    rx.recv_timeout(TIMEOUT).unwrap();
                }));
                ready.recv_timeout(TIMEOUT).unwrap();
            }
        }

        let (resume, resumed) = mpsc::channel();
        let (done, finished) = mpsc::channel();
        let parent = rt.spawn(async move {
            let mut child = Some(async move {
                for peer in release {
                    peer.send(()).unwrap();
                }
                resumed.recv_timeout(TIMEOUT).unwrap();
                done.send(()).unwrap();
            });
            poll_fn(|cx| {
                if let Some(child) = child.take() {
                    for _ in 0..fill {
                        drop(tokio::spawn(async {}));
                    }
                    drop(tokio::spawn(child));
                    // A wake inside the poll takes the requeue path.
                    cx.waker().wake_by_ref();
                    Poll::Pending
                } else {
                    Poll::Ready(())
                }
            })
            .await;
            resume.send(()).unwrap();
        });
        finished.recv_timeout(TIMEOUT).unwrap();
        rt.block_on(parent).unwrap();
    }
}

#[test]
#[allow(
    clippy::waker_clone_wake,
    reason = "exercise two owned wake calls and a late owned wake after completion"
)]
fn owned_wake_local_and_foreign_workers() {
    let runtime = || {
        runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .build()
            .unwrap()
    };
    let home = runtime();
    let other = runtime();
    for source in [&home, &other] {
        let (tx, rx) = mpsc::channel();
        let mut first = true;
        let receiver = home.spawn(poll_fn(move |cx| {
            if first {
                first = false;
                tx.send(cx.waker().clone()).unwrap();
                Poll::Pending
            } else {
                Poll::Ready(std::thread::current().id())
            }
        }));
        let waker = rx.recv().unwrap();
        // On one worker, this barrier runs after the Pending transition.
        let worker = home
            .block_on(home.spawn(async { std::thread::current().id() }))
            .unwrap();
        let final_waker = home
            .block_on(source.spawn(async move {
                waker.clone().wake();
                waker.clone().wake();
                waker
            }))
            .unwrap();
        assert_eq!(home.block_on(receiver).unwrap(), worker);
        home.block_on(source.spawn(async move { final_waker.wake() }))
            .unwrap();
    }
}
