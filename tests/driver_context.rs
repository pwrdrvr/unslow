#![cfg(feature = "tokio")]

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::thread;
use tokio::runtime::{Builder, Handle};
use unslow as tokio;

#[test]
fn stock_connection_task_can_submit_application_work_to_the_owner() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let explicit = rt.handle().clone();
    let caller = thread::current().id();
    let driver = rt.block_on(async move {
        let driver = ::tokio::runtime::Handle::current().id();
        ::tokio::spawn(async move {
            let connection = thread::current().id();
            assert_ne!(connection, caller);
            assert_eq!(::tokio::runtime::Handle::current().id(), driver);
            assert_eq!(unslow::worker_id(), None);
            let worker = explicit
                .spawn(async { thread::current().id() })
                .await
                .unwrap();
            assert_ne!(worker, connection);
            ::tokio::task::yield_now().await;

            let returned = tokio::spawn(async move {
                assert_eq!(unslow::worker_id(), Some(0));
                assert_eq!(thread::current().id(), worker);
                let grandchild = tokio::spawn(async move {
                    assert_eq!(thread::current().id(), worker);
                    ::tokio::spawn(async {
                        assert_eq!(unslow::worker_id(), None);
                        assert_eq!(Handle::current().metrics().num_workers(), 1);
                        thread::current().id()
                    })
                    .await
                    .unwrap()
                });
                grandchild.await.unwrap()
            })
            .await
            .unwrap();
            assert_eq!(returned, connection);
            assert_eq!(thread::current().id(), connection);
            connection
        })
        .await
        .unwrap()
    });
    assert_ne!(driver, caller);
    assert_eq!(rt.metrics().spawns, 3);
    assert_eq!(rt.metrics().nested_spawns, 1);
    assert!(Handle::try_current().is_err());
}

#[test]
fn a_temporary_entry_cannot_block_the_driver_or_lose_its_context() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_time()
        .build()
        .unwrap();
    let other = Builder::new_multi_thread()
        .worker_threads(2)
        .enable_io()
        .build()
        .unwrap();
    let b = other.handle().clone();
    rt.block_on(async move {
        ::tokio::spawn(async move {
            let driver = ::tokio::runtime::Handle::current().id();
            {
                let _guard = b.enter();
                assert_eq!(Handle::current().metrics().num_workers(), 2);
                assert_ne!(::tokio::runtime::Handle::current().id(), driver);
                assert!(catch_unwind(AssertUnwindSafe(|| b.block_on(async {}))).is_err());
                assert!(catch_unwind(|| unslow::block_on(async {})).is_err());
            }
            assert_eq!(::tokio::runtime::Handle::current().id(), driver);
            assert_eq!(Handle::current().metrics().num_workers(), 1);
            let count = tokio::spawn(async { Handle::current().metrics().num_workers() });
            assert_eq!(count.await.unwrap(), 1);
        })
        .await
        .unwrap()
    });
}

#[test]
fn shutdown_from_driver_rejects_new_submissions() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_io()
        .build()
        .unwrap();
    let handle = rt.handle().clone();
    let task = {
        let _guard = handle.enter();
        ::tokio::spawn(async move {
            drop(rt);
            assert!(tokio::spawn(async {}).await.unwrap_err().is_cancelled());
        })
    };
    unslow::block_on(task).unwrap();
    assert_eq!(handle.metrics().live, 0);
}

#[cfg(tokio_unstable)]
#[test]
fn alt_timer_keeps_stock_service_and_explicit_application_placement_distinct() {
    let runtime = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_alt_timer()
        .enable_eager_driver_handoff()
        .enable_all()
        .build()
        .unwrap();
    let id = runtime.handle().id();
    runtime.block_on(async {
        let (server, worker) = ::tokio::spawn(async move {
            assert_eq!(Handle::current().id(), id);
            assert_eq!(unslow::worker_id(), None);
            let server = thread::current().id();
            ::tokio::time::sleep(std::time::Duration::from_millis(1)).await;
            let worker = unslow::spawn(async move {
                assert_eq!(unslow::worker_id(), Some(0));
                assert_eq!(Handle::current().id(), id);
                ::tokio::time::sleep(std::time::Duration::from_millis(2)).await;
                thread::current().id()
            })
            .await
            .unwrap();
            assert_eq!(Handle::current().id(), id);
            (server, worker)
        })
        .await
        .unwrap();
        assert_ne!(server, worker);
    });
    assert_eq!(runtime.metrics().spawns, 1);
}
