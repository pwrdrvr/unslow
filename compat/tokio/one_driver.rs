//! A one-owner application setup. Keep the reactor and ordinary tasks on
//! the same thread while a possibly blocking root stays on the caller.
//! Use this from synchronous code. Spawned tasks must cooperate.

use std::future::Future;
use std::marker::PhantomData;
use std::rc::Rc;
use std::thread;
use tokio::runtime::{Handle, Runtime};
use tokio::sync::oneshot;

pub struct Driver {
    handle: Handle,
    stop: Option<oneshot::Sender<()>>,
    thread: Option<thread::JoinHandle<()>>,
    // The root owns the shutdown join. Never move it onto a spawned task.
    _root: PhantomData<Rc<()>>,
}

impl Driver {
    pub fn start(rt: Runtime) -> Self {
        use tokio::runtime::RuntimeFlavor;
        assert_eq!(rt.handle().runtime_flavor(), RuntimeFlavor::CurrentThread);
        assert_eq!(rt.metrics().num_workers(), 1);
        let handle = rt.handle().clone();
        let (stop, stopped) = oneshot::channel();
        let (ready, started) = std::sync::mpsc::sync_channel(0);
        let thread = thread::spawn(move || {
            rt.block_on(async move {
                if ready.send(()).is_ok() {
                    let _ = stopped.await;
                }
            });
        });
        started.recv().expect("driver failed to start");
        Self {
            handle,
            stop: Some(stop),
            thread: Some(thread),
            _root: PhantomData,
        }
    }

    pub fn block_on<F: Future>(&self, root: F) -> F::Output {
        self.handle.block_on(root)
    }

    // Used by the scheduler probe. The HTTP server uses Handle::current.
    #[allow(dead_code)]
    pub fn metrics(&self) -> tokio::runtime::RuntimeMetrics {
        self.handle.metrics()
    }
}

impl Drop for Driver {
    fn drop(&mut self) {
        drop(self.stop.take());
        let joined = self.thread.take().unwrap().join();
        if let Err(panic) = joined {
            if !thread::panicking() {
                std::panic::resume_unwind(panic);
            }
        }
    }
}

#[cfg(test)]
mod checks {
    use super::*;
    use std::sync::mpsc;
    use std::time::Duration;
    use tokio::runtime::Builder;

    fn setup() -> Driver {
        Driver::start(Builder::new_current_thread().enable_all().build().unwrap())
    }

    #[test]
    fn synchronous_root_can_wait_for_tcp_and_timer_work() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        use tokio::net::{TcpListener, TcpStream};
        let start = thread::current().id();
        let rt = setup();
        let local = Rc::new(42u8);
        let (tx, rx) = mpsc::channel();
        rt.block_on(async {
            let server = tokio::spawn(async move {
                let worker = thread::current().id();
                assert_ne!(worker, start);
                let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
                let addr = listener.local_addr().unwrap();
                let client = tokio::spawn(async move {
                    tokio::time::sleep(Duration::from_millis(1)).await;
                    assert_eq!(worker, thread::current().id());
                    TcpStream::connect(addr)
                        .await
                        .unwrap()
                        .write_u8(42)
                        .await
                        .unwrap();
                });
                let (mut stream, _) = listener.accept().await.unwrap();
                tx.send(stream.read_u8().await.unwrap()).unwrap();
                client.await.unwrap();
            });
            assert_eq!(rx.recv_timeout(Duration::from_secs(3)).unwrap(), *local);
            server.await.unwrap();
        });
    }

    #[test]
    fn shutdown_drops_a_suspended_child() {
        let rt = setup();
        let (tx, rx) = mpsc::channel();
        struct Notify(mpsc::Sender<()>);
        impl Drop for Notify {
            fn drop(&mut self) {
                let _ = self.0.send(());
            }
        }
        let (started, ready) = mpsc::channel();
        rt.block_on(async {
            drop(tokio::spawn(async move {
                let _guard = Notify(tx);
                started.send(()).unwrap();
                std::future::pending::<()>().await;
            }));
        });
        ready.recv_timeout(Duration::from_secs(3)).unwrap();
        drop(rt);
        rx.try_recv().unwrap();
    }
}
