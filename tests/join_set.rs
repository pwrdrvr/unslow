use std::future::pending;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::time::Duration;
use unslow::{Builder, block_on, task::JoinSet, worker_id};

#[test]
fn join_by_completion_order_across_runtime_handles() {
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .build()
        .unwrap();
    let mut set = JoinSet::new();
    let first = set.spawn_on(pending::<u64>(), rt.handle());
    set.spawn_on(
        async {
            assert!(worker_id().is_some());
            19
        },
        rt.handle(),
    );
    assert_eq!(set.len(), 2);
    assert_eq!(block_on(set.join_next()).unwrap().unwrap(), 19);
    assert!(set.try_join_next().is_none());
    first.abort();
    assert!(
        block_on(set.join_next())
            .unwrap()
            .unwrap_err()
            .is_cancelled()
    );
    assert!(set.is_empty());
    assert!(block_on(set.join_next()).is_none());
    drop(rt);
}

#[test]
fn reuse_slots_and_join_each_result_once() {
    let rt = Builder::new_multi_thread()
        .worker_threads(4)
        .build()
        .unwrap();
    rt.block_on(async {
        let mut set = JoinSet::new();
        for _ in 0..32 {
            for i in 0..64 {
                set.spawn(async move {
                    unslow::yield_now().await;
                    i
                });
            }
            let mut seen = 0u64;
            while let Some(job) = set.join_next().await {
                let bit = 1 << job.unwrap();
                assert_eq!(seen & bit, 0);
                seen |= bit;
            }
            assert_eq!(seen, !0);
        }
        set.spawn(async { panic!("set task") });
        assert!(set.join_next().await.unwrap().unwrap_err().is_panic());
        for _ in 0..32 {
            set.spawn(pending());
        }
        set.abort_all();
        assert_eq!(set.len(), 32);
        set.shutdown().await;
        assert!(set.is_empty());
    });
}

#[test]
fn drop_cancels_and_detach_replaces_the_completion_queue() {
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .build()
        .unwrap();
    rt.block_on(async {
        let mut set = JoinSet::new();
        let (tx, rx) = mpsc::channel();
        let (entered, started) = mpsc::channel();
        let (done, got) = mpsc::channel();
        let detached = set.spawn(async move {
            entered.send(()).unwrap();
            rx.recv_timeout(Duration::from_secs(2)).unwrap();
            done.send(()).unwrap();
            1
        });
        started.recv_timeout(Duration::from_secs(2)).unwrap();
        set.detach_all();
        assert!(set.is_empty());
        set.spawn(async { 2 });
        tx.send(()).unwrap();
        got.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(set.join_next().await.unwrap().unwrap(), 2);
        assert!(set.try_join_next().is_none());
        let dropped = Arc::new(AtomicUsize::new(0));
        struct Mark(Arc<AtomicUsize>);
        impl Drop for Mark {
            fn drop(&mut self) {
                self.0.fetch_add(1, SeqCst);
            }
        }
        let marker = Mark(dropped.clone());
        let abort = set.spawn(async move {
            let _marker = marker;
            pending::<i32>().await
        });
        drop(set);
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        while !abort.is_finished() || !detached.is_finished() {
            assert!(std::time::Instant::now() < deadline);
            std::thread::yield_now();
        }
        assert_eq!(dropped.load(SeqCst), 1);
    });
}

#[cfg(feature = "tokio")]
#[test]
fn alias_routes_join_set_and_blocking_closure_back_to_unslow() {
    use unslow as tokio;
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    rt.block_on(async {
        let mut set = tokio::task::JoinSet::new();
        let (tx, rx) = tokio::sync::oneshot::channel();
        set.spawn(async move {
            assert_eq!(worker_id(), Some(0));
            rx.await.unwrap()
        });
        tokio::select! {
            biased;
            _ = set.join_next() => panic!("unreleased task completed"),
            _ = std::future::ready(()) => {}
        }
        let blocking = tokio::task::spawn_blocking(move || {
            assert!(worker_id().is_none());
            let child = tokio::spawn(async { worker_id().unwrap() + 42 });
            tx.send(block_on(child).unwrap()).unwrap();
        });
        let (result, sent) = tokio::join!(set.join_next(), blocking);
        sent.unwrap();
        assert_eq!(result.unwrap().unwrap(), 42);
        assert!(set.is_empty());
    });
    assert_eq!(rt.metrics().spawns, 2);
}
