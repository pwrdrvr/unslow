use std::panic::{AssertUnwindSafe, catch_unwind};
use unslow as tokio;
use unslow::runtime::{Builder, EnterGuard, Handle, Runtime};
use unslow::worker_id;

fn pool(n: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(n)
        .enable_all()
        .build()
        .unwrap()
}

fn current_workers() -> usize {
    Handle::current().metrics().num_workers()
}

#[test]
fn long_lived_synchronous_entry_keeps_independent_roots_distributed() {
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .check_interval(std::time::Duration::from_secs(60))
        .build()
        .unwrap();
    let _scope = rt.enter();
    let (tx, rx) = std::sync::mpsc::channel();
    // No block_on or root poll boundary between these requests. A synchronous
    // reply makes the next request independent even across a long-lived guard.
    for i in 0..132 {
        let tx = tx.clone();
        let task = async move { tx.send(worker_id()).unwrap() };
        let _task = if i % 2 == 0 {
            tokio::spawn(task)
        } else {
            rt.handle().spawn(task)
        };
        assert_eq!(
            rx.recv_timeout(std::time::Duration::from_secs(5)).unwrap(),
            Some(i % 2)
        );
    }
}

#[test]
fn synchronous_entry_routes_spawn_and_restores_after_unwind() {
    let outer = pool(1);
    let inner = pool(2);
    assert!(Handle::try_current().is_none());
    #[cfg(feature = "tokio")]
    assert!(::tokio::runtime::Handle::try_current().is_err());

    let job = {
        let _outer: EnterGuard<'_> = outer.enter();
        assert_eq!(current_workers(), 1);
        assert_eq!(worker_id(), None);
        #[cfg(feature = "tokio")]
        let original = ::tokio::runtime::Handle::current().id();
        let panic = catch_unwind(AssertUnwindSafe(|| {
            let _inner = inner.handle().enter();
            assert_eq!(current_workers(), 2);
            #[cfg(feature = "tokio")]
            assert_ne!(::tokio::runtime::Handle::current().id(), original);
            panic!("unwind inner");
        }));
        assert_eq!(
            *panic.unwrap_err().downcast::<&str>().unwrap(),
            "unwind inner"
        );
        assert_eq!(current_workers(), 1);
        #[cfg(feature = "tokio")]
        assert_eq!(::tokio::runtime::Handle::current().id(), original);
        tokio::spawn(async { (current_workers(), worker_id()) })
    };
    assert!(Handle::try_current().is_none());
    #[cfg(feature = "tokio")]
    assert!(::tokio::runtime::Handle::try_current().is_err());
    assert_eq!(outer.block_on(job).unwrap(), (1, Some(0)));
}

#[test]
fn switching_runtimes_keeps_the_physical_worker_identity() {
    let outer = pool(1);
    let inner = pool(2);
    let a = outer.handle().clone();
    let b = inner.handle().clone();
    #[cfg(feature = "tokio")]
    let driver_b = {
        let _entered = inner.enter();
        ::tokio::runtime::Handle::current().id()
    };
    let check = outer.spawn(async move {
        let id = worker_id();
        assert_eq!(id, Some(0));
        #[cfg(feature = "tokio")]
        let driver_a = ::tokio::runtime::Handle::current().id();
        let (home, away) = {
            let _same = a.enter();
            assert_eq!(worker_id(), id);
            let away = {
                let _other = b.enter();
                assert_eq!(worker_id(), None);
                assert_eq!(current_workers(), 2);
                #[cfg(feature = "tokio")]
                assert_eq!(::tokio::runtime::Handle::current().id(), driver_b);
                assert!(catch_unwind(AssertUnwindSafe(|| b.block_on(async {}))).is_err());
                assert!(catch_unwind(|| unslow::block_on(async {})).is_err());
                {
                    let _back = a.enter();
                    assert_eq!(worker_id(), id);
                    assert_eq!(current_workers(), 1);
                    #[cfg(feature = "tokio")]
                    assert_eq!(::tokio::runtime::Handle::current().id(), driver_a);
                }
                assert_eq!(worker_id(), None);
                #[cfg(feature = "tokio")]
                assert_eq!(::tokio::runtime::Handle::current().id(), driver_b);
                tokio::spawn(async { (current_workers(), worker_id()) })
            };
            assert_eq!(worker_id(), id);
            assert_eq!(current_workers(), 1);
            #[cfg(feature = "tokio")]
            assert_eq!(::tokio::runtime::Handle::current().id(), driver_a);
            (
                tokio::spawn(async { (current_workers(), worker_id()) }),
                away,
            )
        };
        assert_eq!(worker_id(), id);
        #[cfg(feature = "tokio")]
        assert_eq!(::tokio::runtime::Handle::current().id(), driver_a);
        assert_eq!(home.await.unwrap(), (1, id));
        let (count, worker) = away.await.unwrap();
        assert_eq!(count, 2);
        assert!(worker.is_some());
    });
    outer.block_on(check).unwrap();
    assert_eq!(outer.metrics().nested_spawns, 1);
    assert_eq!(inner.metrics().nested_spawns, 0);
}

#[cfg(feature = "tokio")]
#[test]
fn timer_only_entry_can_construct_a_sleep_before_block_on() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_time()
        .build()
        .unwrap();
    let sleep = {
        let _guard = rt.enter();
        tokio::time::sleep(std::time::Duration::from_millis(1))
    };
    rt.block_on(sleep);
    #[cfg(unix)]
    {
        let _guard = rt.enter();
        assert!(catch_unwind(socket_pair).is_err());
    }
}

#[cfg(all(unix, feature = "tokio"))]
fn socket_pair() -> (tokio::net::UnixStream, std::os::unix::net::UnixStream) {
    let (rx, tx) = std::os::unix::net::UnixStream::pair().unwrap();
    rx.set_nonblocking(true).unwrap();
    (tokio::net::UnixStream::from_std(rx).unwrap(), tx)
}

#[cfg(all(unix, feature = "tokio"))]
#[test]
fn register_socket_in_synchronous_scope_with_or_without_timers() {
    use std::io::Write;
    use std::time::Duration;
    use tokio::io::AsyncReadExt;

    for mode in 0..4 {
        let mut builder = Builder::new_multi_thread();
        builder.worker_threads(1);
        let rt = match mode {
            0 => builder.enable_io(),
            1 => builder.enable_io().enable_time(),
            2 => builder.enable_time().enable_io(),
            _ => builder.enable_all(),
        }
        .build()
        .unwrap();
        let (mut rx, mut tx) = {
            let _guard = rt.enter();
            socket_pair()
        };
        assert!(::tokio::runtime::Handle::try_current().is_err());
        tx.write_all(&[42]).unwrap();
        rt.block_on(async move {
            if mode == 0 {
                assert!(catch_unwind(|| tokio::time::sleep(Duration::ZERO)).is_err());
            } else {
                tokio::time::sleep(Duration::from_millis(1)).await;
            }
            assert_eq!(rx.read_u8().await.unwrap(), 42);
        });
    }
}
