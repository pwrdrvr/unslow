use crate::runtime::Handle;
use crate::scheduler::Core;
use std::cell::{Cell, RefCell};
use std::fmt;
use std::future::Future;
use std::marker::PhantomData;
use std::pin::pin;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::task::{Context, Poll, Wake, Waker};
use std::thread::{self, Thread};

struct Current {
    handle: Handle,
    worker: Option<usize>,
    // Retain the physical worker's identity across a temporary switch of
    // runtimes, including A -> B -> A. A switch cannot make block_on safe.
    physical: Option<(Arc<Core>, usize)>,
    depth: usize,
    // Only a block_on caller has poll boundaries limiting a root burst.
    // A synchronous guard can remain active across independent requests.
    admission: Option<Cell<Admission>>,
}

#[derive(Clone, Copy, Default)]
struct Admission {
    issued: usize,
    remaining: usize,
    owner: usize,
    burst: bool,
}

thread_local! {
    static CURRENT: RefCell<Option<Current>> = const { RefCell::new(None) };
}

// Dropping a closure can run user code (notably a rejected spawn's future).
// Keep it outside the TLS borrow on the no-context path. Thread-local
// destructors running after CURRENT was destroyed are external callers too.
fn inspect<T>(f: impl FnOnce(&Current) -> T) -> Option<T> {
    let mut action = Some(f);
    CURRENT
        .try_with(|cell| {
            let current = cell.borrow();
            let current = current.as_ref()?;
            Some(action.take().unwrap()(current))
        })
        .ok()
        .flatten()
}

/// Physical worker of the currently entered runtime, or `None` when this
/// thread is not one of its workers. IDs are zero-based and runtime-local.
pub fn worker_id() -> Option<usize> {
    inspect(|c| c.worker).flatten()
}

pub(crate) fn on_worker() -> bool {
    inspect(|c| c.physical.is_some()).unwrap_or(false)
}

pub(crate) fn current() -> Option<Handle> {
    inspect(|c| c.handle.clone())
}

pub(crate) fn local_worker(core: &Arc<Core>) -> Option<usize> {
    inspect(|c| {
        let (home, worker) = c.physical.as_ref()?;
        Arc::ptr_eq(home, core).then_some(*worker)
    })
    .flatten()
}

/// Restores the previous runtime on drop. Keep this guard on the entering
/// thread and drop nested guards in reverse order. Dropping them out of
/// order panics and can leave thread-local contexts installed.
#[must_use = "keep the guard in scope while using the entered runtime"]
pub struct EnterGuard<'a> {
    previous: Option<Current>,
    depth: usize,
    #[cfg(feature = "tokio")]
    _driver: Option<tokio::runtime::EnterGuard<'a>>,
    _thread: PhantomData<(&'a Handle, Rc<()>)>,
}

impl fmt::Debug for EnterGuard<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EnterGuard").finish_non_exhaustive()
    }
}

impl Drop for EnterGuard<'_> {
    fn drop(&mut self) {
        let removed = CURRENT.try_with(|slot| {
            let mut slot = slot.borrow_mut();
            if slot.as_ref().map(|c| c.depth) != Some(self.depth) {
                return None;
            }
            std::mem::replace(&mut *slot, self.previous.take())
        });
        if matches!(removed, Ok(None)) && !thread::panicking() {
            panic!("runtime enter guards must be dropped in reverse order");
        }
    }
}

pub(crate) enum Scope {
    Worker(usize),
    BlockOn,
    Synchronous,
}

pub(crate) fn guard(handle: &Handle, scope: Scope) -> EnterGuard<'_> {
    #[cfg(feature = "tokio")]
    let driver = handle.core.driver.as_ref().map(|h| h.enter());
    let (previous, depth) = CURRENT.with_borrow_mut(|slot| {
        let depth = slot.as_ref().map_or(1, |c| c.depth + 1);
        let physical = match scope {
            Scope::Worker(id) => Some((handle.core.clone(), id)),
            _ => slot.as_ref().and_then(|c| c.physical.clone()),
        };
        let local = physical
            .as_ref()
            .and_then(|(home, id)| Arc::ptr_eq(home, &handle.core).then_some(*id));
        let previous = slot.replace(Current {
            handle: handle.clone(),
            worker: local,
            physical,
            depth,
            admission: matches!(scope, Scope::BlockOn).then(Cell::default),
        });
        (previous, depth)
    });
    EnterGuard {
        previous,
        depth,
        #[cfg(feature = "tokio")]
        _driver: driver,
        _thread: PhantomData,
    }
}

// Low-rate roots spread evenly. Once a caller has produced a full burst
// without suspending, place small contiguous groups on the same owner.
// Every item is published immediately, even if the caller then blocks.
pub(crate) fn root_owner(core: &Core, next: impl Fn() -> usize) -> usize {
    inspect(|c| {
        let Some(admission) = &c.admission else {
            return next();
        };
        if !std::ptr::eq(Arc::as_ptr(&c.handle.core), core) {
            return next();
        }
        let mut a = admission.get();
        if a.remaining == 0 {
            a.owner = next();
            if a.burst || a.issued >= core.config.overload {
                a.remaining = core.config.overload.min(32) - 1;
            }
        } else {
            a.remaining -= 1;
        }
        a.issued = a.issued.saturating_add(1);
        admission.set(a);
        a.owner
    })
    .unwrap_or_else(next)
}

// Avoid a contended reference-count operation on every nested spawn.
pub(crate) fn with_current<T>(f: impl FnOnce(&Handle, Option<usize>) -> T) -> T {
    inspect(|c| f(&c.handle, c.worker)).expect("unslow::spawn requires an Unslow runtime context")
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
    assert!(!on_worker(), "cannot block_on from an Unslow worker");
    let notify = Arc::new(Notify {
        thread: thread::current(),
        ready: AtomicBool::new(false),
    });
    let waker = Waker::from(notify.clone());
    let mut context = Context::from_waker(&waker);
    let mut future = pin!(future);
    loop {
        inspect(|c| {
            if let Some(admission) = &c.admission {
                admission.set(Admission {
                    burst: admission.get().issued >= c.handle.core.config.overload,
                    ..Admission::default()
                });
            }
        });
        if let Poll::Ready(value) = future.as_mut().poll(&mut context) {
            return value;
        }
        while !notify.ready.swap(false, Ordering::Acquire) {
            thread::park();
        }
    }
}
