#![cfg(feature = "test-util")]

use std::future::pending;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;
use unslow::sync::oneshot;
use unslow::time::{self, Instant};
use unslow::{Builder, Runtime, spawn, worker_id, yield_now};

fn paused() -> Runtime {
    Builder::new_current_thread()
        .enable_time()
        .start_paused(true)
        .build()
        .unwrap()
}

#[test]
fn neither_a_ready_root_nor_a_runnable_child_allows_a_time_jump() {
    let rt = paused();
    rt.block_on(async {
        let start = Instant::now();
        let early = spawn(async move {
            time::sleep(Duration::from_secs(2)).await;
            start.elapsed()
        });
        let late = spawn(async move {
            time::sleep(Duration::from_secs(5)).await;
            start.elapsed()
        });
        for _ in 0..16 {
            yield_now().await;
            assert_eq!(start.elapsed(), Duration::ZERO);
        }
        assert_eq!(rt.metrics().polls, 2);
        spawn(async move {
            for _ in 0..32 {
                yield_now().await;
                assert_eq!(start.elapsed(), Duration::ZERO);
            }
        })
        .await
        .unwrap();
        assert_eq!(early.await.unwrap(), Duration::from_secs(2));
        assert_eq!(start.elapsed(), Duration::from_secs(2));
        assert_eq!(late.await.unwrap(), Duration::from_secs(5));
        assert_eq!(start.elapsed(), Duration::from_secs(5));
    });
}

#[test]
fn explicit_running_clock_can_pause_advance_and_resume() {
    let rt = Builder::new_current_thread()
        .start_paused(false)
        .enable_time()
        .build()
        .unwrap();
    rt.block_on(async {
        time::pause();
        let start = Instant::now();
        time::advance(Duration::from_micros(250)).await;
        assert_eq!(start.elapsed(), Duration::from_micros(250));
        spawn(async { time::advance(Duration::from_micros(750)).await })
            .await
            .unwrap();
        assert_eq!(start.elapsed(), Duration::from_millis(1));
        time::resume();
        time::pause();
    });
}

#[test]
#[should_panic(expected = "current-thread")]
fn a_pool_cannot_start_paused() {
    let _ = Builder::new_multi_thread().start_paused(true).build();
}

#[test]
fn handle_only_drives_its_root_and_runtime_resumes_the_same_clock() {
    let rt = paused();
    let (tx, rx) = oneshot::channel();
    let job = rt.spawn(async move {
        let start = Instant::now();
        tx.send(start).unwrap();
        time::sleep(Duration::from_secs(60)).await;
        start.elapsed()
    });
    let start = rt.block_on(rx).unwrap();
    rt.handle().block_on(async {
        yield_now().await;
        assert_eq!(start.elapsed(), Duration::ZERO);
        assert!(!job.is_finished());
    });
    assert_eq!(rt.block_on(job).unwrap(), Duration::from_secs(60));
}

#[test]
fn caller_handover_keeps_child_wakes_and_external_roots_live() {
    let rt = &paused();
    let (started, ready) = mpsc::channel();
    let (resume, wait) = oneshot::channel();
    let (signal, wake) = oneshot::channel();
    let (entered, entering) = mpsc::channel();
    let limit = Duration::from_secs(5);
    thread::scope(|s| {
        let owner = s.spawn(move || {
            rt.block_on(async {
                spawn(async move {
                    started.send(thread::current().id()).unwrap();
                    wait.await.unwrap();
                })
                .await
                .unwrap();
            });
        });
        let first = ready.recv_timeout(limit).unwrap();
        let (finish, finished) = oneshot::channel();
        let (events, next) = mpsc::channel();
        let waiter = s.spawn(move || {
            let here = Rc::new(thread::current().id());
            rt.block_on(async {
                entered.send(()).unwrap();
                wake.await.unwrap();
                assert_eq!(*here, thread::current().id());
                events.send(()).unwrap();
                finished.await.unwrap();
                let driver = spawn(async {
                    time::sleep(Duration::from_secs(1)).await;
                    thread::current().id()
                })
                .await
                .unwrap();
                assert_eq!(driver, *here);
            });
        });
        entering.recv_timeout(limit).unwrap();
        signal.send(()).unwrap();
        next.recv_timeout(limit).unwrap();
        let id = rt.spawn(async { thread::current().id() });
        assert_eq!(unslow::block_on(id).unwrap(), first);
        resume.send(()).unwrap();
        owner.join().unwrap();
        finish.send(()).unwrap();
        waiter.join().unwrap();
    });
}

#[test]
fn panic_releases_the_driver_after_one_turn() {
    let rt = paused();
    let (tx, rx) = oneshot::channel();
    let job = rt.spawn(async move {
        tx.send(()).unwrap();
        yield_now().await;
        42
    });
    let result = catch_unwind(AssertUnwindSafe(|| {
        rt.block_on(async {
            rx.await.unwrap();
            panic!("root");
        });
    }));
    assert!(result.is_err());
    assert_eq!(rt.metrics().queued, 1);
    assert_eq!(rt.block_on(job).unwrap(), 42);
    let failed = rt.spawn(async { panic!("child") });
    assert!(rt.block_on(failed).unwrap_err().is_panic());
    rt.block_on(async {
        time::sleep(Duration::from_secs(1)).await;
        assert_eq!(worker_id(), None);
    });
}

#[cfg(unix)]
#[test]
fn ready_datagram_is_processed_before_a_future_deadline() {
    use unslow::net::UnixDatagram;

    let rt = Builder::new_current_thread()
        .start_paused(true)
        .enable_all()
        .build()
        .unwrap();
    rt.block_on(async {
        let start = Instant::now();
        let (tx, rx) = UnixDatagram::pair().unwrap();
        tx.send(&[7]).await.unwrap();
        let job = spawn(async move {
            let mut bytes = [0];
            rx.recv(&mut bytes).await.unwrap();
            assert_eq!(worker_id(), Some(0));
            (bytes, start.elapsed())
        });
        time::sleep(Duration::from_millis(100)).await;
        assert_eq!(job.await.unwrap(), ([7], Duration::ZERO));
        assert_eq!(start.elapsed(), Duration::from_millis(100));
    });
}

#[test]
fn shutdown_drops_unpolled_suspended_and_stock_futures_with_a_live_handle() {
    struct Mark(mpsc::Sender<()>);
    impl Drop for Mark {
        fn drop(&mut self) {
            self.0.send(()).unwrap();
        }
    }
    let rt = paused();
    let handle = rt.handle().clone();
    let (tx, drops) = mpsc::channel();
    let (start, started) = oneshot::channel();
    let (stock_start, stock_started) = oneshot::channel();
    let mark = Mark(tx.clone());
    let child = rt.spawn(async move {
        let _mark = mark;
        start.send(()).unwrap();
        pending::<()>().await;
    });
    let stock = {
        let _guard = rt.enter();
        let mark = Mark(tx.clone());
        tokio::spawn(async move {
            let _mark = mark;
            stock_start.send(()).unwrap();
            pending::<()>().await;
        })
    };
    rt.block_on(async {
        started.await.unwrap();
        stock_started.await.unwrap();
    });
    let mark = Mark(tx);
    let queued = rt.spawn(async move { drop(mark) });
    drop(rt);
    assert_eq!(drops.try_iter().count(), 3);
    assert_eq!(handle.metrics().live, 0);
    assert!(unslow::block_on(queued).unwrap_err().is_cancelled());
    assert!(unslow::block_on(child).unwrap_err().is_cancelled());
    assert!(unslow::block_on(stock).unwrap_err().is_cancelled());
}
