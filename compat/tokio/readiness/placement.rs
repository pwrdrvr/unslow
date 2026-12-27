//! The timing programs do not contain these identity checks.
#![cfg(unix)]
use std::future::Future;
use std::io::Write;
use std::os::unix::net::UnixStream;
use std::thread;
use tokio::io::AsyncReadExt;
use tokio::runtime::{Builder, Handle};
use tokio::sync::oneshot;

async fn placement(driver_reader: bool) {
    let (socket, mut peer) = UnixStream::pair().unwrap();
    socket.set_nonblocking(true).unwrap();
    let mut reader = tokio::net::UnixStream::from_std(socket).unwrap();
    let owner = Handle::current().id();
    let driver = upstream::runtime::Handle::current().id();
    let (armed, ready) = oneshot::channel();
    let reader = async move {
        assert_eq!(owner, Handle::current().id());
        assert_eq!(driver, upstream::runtime::Handle::current().id());
        armed.send(()).unwrap();
        assert_eq!(reader.read_u8().await.unwrap(), 42);
        assert_eq!(tokio::worker_id().is_none(), driver_reader);
        assert_eq!(upstream::task::try_id().is_some(), driver_reader);
        assert_eq!(thread::current().name() == Some("unslow-io"), driver_reader);
        thread::current().id()
    };
    let join = if driver_reader {
        let task = upstream::spawn(reader);
        Box::pin(async move { task.await.unwrap() })
            as std::pin::Pin<Box<dyn Future<Output = thread::ThreadId> + Send>>
    } else {
        let task = tokio::spawn(reader);
        Box::pin(async move { task.await.unwrap() })
    };
    ready.await.unwrap();
    let mut jobs = Vec::new();
    for _ in 0..24 {
        jobs.push(tokio::spawn(async move {
            assert!(tokio::worker_id().is_some());
            assert_eq!(Handle::current().id(), owner);
            assert_eq!(upstream::runtime::Handle::current().id(), driver);
            assert!(upstream::task::try_id().is_none());
            thread::current().id()
        }));
    }
    peer.write_all(&[42]).unwrap();
    let reader_thread = join.await;
    for handle in jobs {
        let worker = handle.await.unwrap();
        if driver_reader {
            assert_ne!(reader_thread, worker);
        }
    }
}

#[test]
fn origin_and_queue_setup_do_not_change_the_execution_boundary() {
    for threshold in [16, 32] {
        let rt = Builder::new_multi_thread()
            .worker_threads(12)
            .overload_threshold(threshold)
            .enable_all()
            .build()
            .unwrap();
        for driver in [false, true] {
            rt.block_on(placement(driver));
            rt.block_on(rt.spawn(placement(driver))).unwrap();
        }
    }
}
