use crate::runtime::Handle;
use crate::scheduler::Core;
use std::cell::RefCell;
use std::future::Future;
use std::pin::pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::task::{Context, Poll, Wake, Waker};
use std::thread::{self, Thread};

struct Current {
    handle: Handle,
    worker: Option<usize>,
}

thread_local! {
    static CURRENT: RefCell<Option<Current>> = const { RefCell::new(None) };
}

/// Physical worker executing the current poll, or `None` outside a worker.
/// IDs are zero-based and local to one runtime.
pub fn worker_id() -> Option<usize> {
    CURRENT.with_borrow(|c| c.as_ref().and_then(|c| c.worker))
}

pub(crate) fn current() -> Option<Handle> {
    CURRENT.with_borrow(|c| c.as_ref().map(|c| c.handle.clone()))
}

pub(crate) fn local_worker(core: &Arc<Core>) -> Option<usize> {
    CURRENT.with_borrow(|c| {
        c.as_ref()
            .filter(|c| Arc::ptr_eq(&c.handle.core, core))
            .and_then(|c| c.worker)
    })
}

pub(crate) fn enter<T>(handle: &Handle, worker: Option<usize>, f: impl FnOnce() -> T) -> T {
    struct Reset(Option<Current>);
    impl Drop for Reset {
        fn drop(&mut self) {
            CURRENT.replace(self.0.take());
        }
    }

    #[cfg(feature = "tokio")]
    let _driver = handle.core.driver.as_ref().map(|h| h.enter());
    let _reset = Reset(CURRENT.replace(Some(Current {
        handle: handle.clone(),
        worker,
    })));
    f()
}

// Avoid a contended reference-count operation on every nested spawn.
pub(crate) fn with_current<T>(f: impl FnOnce(&Handle, Option<usize>) -> T) -> T {
    CURRENT.with_borrow(|c| {
        let c = c
            .as_ref()
            .expect("unslow::spawn requires an Unslow runtime context");
        f(&c.handle, c.worker)
    })
}

struct Notify {
    thread: Thread,
    ready: AtomicBool,
}

impl Wake for Notify {
    fn wake(self: Arc<Self>) {
        self.wake_by_ref();
    }
    fn wake_by_ref(self: &Arc<Self>) {
        if !self.ready.swap(true, Ordering::Release) {
            self.thread.unpark();
        }
    }
}

/// Run a possibly borrowed, non-`Send` future on the calling thread, without
/// installing a runtime. Use `Runtime::block_on` for a spawn and driver context.
/// Panics if called on an Unslow worker.
pub fn block_on<F: Future>(future: F) -> F::Output {
    assert!(
        worker_id().is_none(),
        "cannot block_on from an Unslow worker"
    );
    let notify = Arc::new(Notify {
        thread: thread::current(),
        ready: AtomicBool::new(false),
    });
    let waker = Waker::from(notify.clone());
    let mut context = Context::from_waker(&waker);
    let mut future = pin!(future);
    loop {
        if let Poll::Ready(value) = future.as_mut().poll(&mut context) {
            return value;
        }
        while !notify.ready.swap(false, Ordering::Acquire) {
            thread::park();
        }
    }
}
