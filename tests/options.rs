use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, mpsc};
use std::time::Duration;
use unslow::{Builder, Handle, spawn};

#[test]
fn park_callback_can_submit_and_recheck_without_waiting_for_a_second_edge() {
    let (send, recv) = mpsc::channel();
    let arm = AtomicBool::new(true);
    let starts = Arc::new(AtomicUsize::new(0));
    let stops = Arc::new(AtomicUsize::new(0));
    let enter = starts.clone();
    let exit = stops.clone();
    let rt = Builder::new_multi_thread()
        .name("first")
        .worker_threads(1)
        .on_thread_start(move || {
            enter.fetch_add(1, Ordering::Relaxed);
        })
        .on_thread_stop(move || {
            exit.fetch_add(1, Ordering::Relaxed);
        })
        .on_thread_park(move || {
            if arm.swap(false, Ordering::SeqCst) {
                // A metrics snapshot takes both the inbox and queue locks.
                let _stats = Handle::current().metrics();
                let send = send.clone();
                drop(spawn(async move {
                    send.send(Handle::current().name().unwrap().to_owned())
                        .unwrap();
                }));
            }
        })
        .build()
        .unwrap();
    assert_eq!(recv.recv_timeout(Duration::from_secs(3)).unwrap(), "first");
    drop(rt);
    assert_eq!(starts.load(Ordering::Relaxed), 1);
    assert_eq!(stops.load(Ordering::Relaxed), 1);
}

#[test]
fn wrap_enters_the_requested_runtime_per_poll_and_restores_the_caller() {
    let a = Builder::new_multi_thread()
        .worker_threads(1)
        .name("a")
        .build()
        .unwrap();
    let b = Builder::new_multi_thread()
        .worker_threads(1)
        .name("b")
        .build()
        .unwrap();
    a.block_on(async {
        assert_eq!(Handle::current().name(), Some("a"));
        let answer = b
            .wrap(async {
                assert_eq!(Handle::current().name(), Some("b"));
                unslow::yield_now().await;
                spawn(async { Handle::current().id() }).await.unwrap()
            })
            .await;
        assert_eq!(answer, b.handle().id());
        assert_eq!(Handle::current().name(), Some("a"));
    });
    assert!(Handle::try_current().unwrap_err().is_missing_context());
}
