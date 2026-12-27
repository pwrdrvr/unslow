use crate::runtime::Handle;
use crate::scheduler::Core;
use std::cell::{Cell, RefCell};
use std::fmt;
use std::future::Future;
use std::marker::PhantomData;
use std::pin::pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard};
use std::task::{Context, Poll, Wake, Waker};
use std::thread::{self, Thread};

struct Current {
    handle: Handle,
    worker: Option<usize>,
    // Retain the physical worker's identity across a temporary switch of
    // runtimes, including A -> B -> A. A switch cannot make block_on safe.
    physical: Physical,
    depth: usize,
    // Only a block_on caller has poll boundaries limiting a root burst.
    // A synchronous guard can remain active across independent requests.
    admission: Option<Cell<Admission>>,
}

#[derive(Clone)]
enum Physical {
    External,
    Root,
    Caller(Arc<Core>),
    Worker(Arc<Core>, usize),
    Helper(Arc<Core>, usize),
    #[cfg(feature = "rt")]
    Driver,
}

impl Physical {
    fn worker(&self, core: &Arc<Core>) -> Option<usize> {
        match self {
            Self::Worker(home, id) | Self::Helper(home, id) if Arc::ptr_eq(home, core) => Some(*id),
            _ => None,
        }
    }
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
    #[cfg(feature = "rt")]
    static LOCAL: Cell<bool> = const { Cell::new(false) };
}

// Local tasks can't move with their scheduler. Tokio enforces this when
// its runtime is driving the caller, but a native root has no such guard.
#[cfg(feature = "rt")]
pub(crate) fn with_local<T>(f: impl FnOnce() -> T) -> T {
    struct RestoreLocal(bool);
    impl Drop for RestoreLocal {
        fn drop(&mut self) {
            LOCAL.set(self.0);
        }
    }
    let _guard = RestoreLocal(LOCAL.replace(true));
    f()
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

/// Worker of the currently entered runtime. IDs are zero-based and
/// runtime-local. A current-thread runtime reports `Some(0)` while polling a
/// spawned task. Root futures and external threads see `None`.
pub fn worker_id() -> Option<usize> {
    inspect(|c| c.worker).flatten()
}

pub(crate) fn caller_index() -> Option<usize> {
    inspect(|c| active_caller(&c.handle.core))
        .unwrap_or(false)
        .then_some(0)
}

pub(crate) fn active_caller(core: &Core) -> bool {
    let matches = inspect(|c| {
        matches!(&c.physical, Physical::Caller(home)
        if std::ptr::eq(core, Arc::as_ptr(home)))
    })
    .unwrap_or(false);
    if !matches {
        return false;
    }
    #[cfg(feature = "rt")]
    if core.caller_clock.get().is_some() {
        return tokio::runtime::worker_index() == Some(0);
    }
    core.active_caller()
}

/// No Unslow runtime can currently be entered through thread-local state.
#[derive(Debug, Clone)]
pub struct TryCurrentError {
    destroyed: bool,
}

impl TryCurrentError {
    /// There is no entered Unslow runtime.
    pub fn is_missing_context(&self) -> bool {
        !self.destroyed
    }
    /// The calling thread's runtime TLS was already destroyed.
    pub fn is_thread_local_destroyed(&self) -> bool {
        self.destroyed
    }
}

impl fmt::Display for TryCurrentError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(if self.destroyed {
            "Unslow thread-local context has been destroyed"
        } else {
            "no current Unslow runtime"
        })
    }
}
impl std::error::Error for TryCurrentError {}

pub(crate) fn try_current() -> Result<Handle, TryCurrentError> {
    CURRENT
        .try_with(|slot| slot.borrow().as_ref().map(|c| c.handle.clone()))
        .map_err(|_| TryCurrentError { destroyed: true })?
        .ok_or(TryCurrentError { destroyed: false })
}

#[cfg(feature = "test-util")]
pub(crate) fn current() -> Option<Handle> {
    inspect(|c| c.handle.clone())
}

#[cfg(all(feature = "rt", tokio_unstable))]
pub(crate) fn observed_handle() -> Option<Handle> {
    // Submission under with_current uses a closure, which would hide
    // the application call site requested by diagnostics.
    inspect(|c| {
        (cfg!(feature = "taskdump") || c.handle.core.recorder.is_some()).then(|| c.handle.clone())
    })
    .flatten()
}

pub(crate) fn local_worker(core: &Arc<Core>) -> Option<usize> {
    inspect(|c| c.physical.worker(core)).flatten()
}

pub(crate) fn primary_worker(core: &Arc<Core>) -> Option<usize> {
    inspect(|c| match &c.physical {
        Physical::Worker(home, id) if Arc::ptr_eq(home, core) => Some(*id),
        _ => None,
    })
    .flatten()
}

pub(crate) fn on_worker(core: *const Core) -> bool {
    inspect(|c| matches!(&c.physical, Physical::Worker(home, _) | Physical::Helper(home, _) if Arc::as_ptr(home) == core))
        .unwrap_or(false)
}

/// Restores the previous runtime on drop. Keep this guard on the entering
/// thread and drop nested guards in reverse order. Dropping them out of
/// order panics and can leave thread-local contexts installed.
#[must_use = "keep the guard in scope while using the entered runtime"]
pub struct EnterGuard<'a> {
    _restore: Restore,
    #[cfg(feature = "rt")]
    _driver: Option<tokio::runtime::EnterGuard<'a>>,
    // The guard restores *owned* handles. Neither drop path dereferences
    // the handle used to enter. The marker only prevents transfer between
    // threads, including when driver support isn't linked.
    _thread: PhantomData<(&'a (), MutexGuard<'static, ()>)>,
}

impl fmt::Debug for EnterGuard<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EnterGuard").finish_non_exhaustive()
    }
}

// The guard owns the previous contexts. Restoring them does not borrow
// the entered runtime, which may already have been shut down.
struct Restore {
    // Shared references to the guard are inert. Mutable access uses get_mut
    // only, never locks. The suspended admission Cell cannot be shared.
    previous: Mutex<Option<Current>>,
    depth: usize,
}

impl Drop for Restore {
    fn drop(&mut self) {
        let removed = CURRENT.try_with(|slot| {
            let mut slot = slot.borrow_mut();
            if slot.as_ref().map(|c| c.depth) != Some(self.depth) {
                return None;
            }
            std::mem::replace(&mut *slot, self.previous.get_mut().unwrap().take())
        });
        if matches!(removed, Ok(None)) && !thread::panicking() {
            panic!("runtime enter guards must be dropped in reverse order");
        }
    }
}

pub(crate) enum Scope {
    Worker(usize),
    Helper(usize),
    Blocking,
    Caller,
    #[cfg(feature = "rt")]
    Driver,
    BlockOn,
    Synchronous,
}

pub(crate) fn guard(handle: &Handle, scope: Scope) -> EnterGuard<'_> {
    if matches!(scope, Scope::BlockOn | Scope::Synchronous) {
        Core::end_external_burst();
    }
    #[cfg(feature = "rt")]
    let driver = handle.core.driver.as_ref().map(|h| h.enter());
    EnterGuard {
        _restore: install(handle, scope),
        #[cfg(feature = "rt")]
        _driver: driver,
        _thread: PhantomData,
    }
}

fn install(handle: &Handle, scope: Scope) -> Restore {
    let (previous, depth) = CURRENT.with_borrow_mut(|slot| {
        let depth = slot.as_ref().map_or(1, |c| c.depth + 1);
        let physical = match scope {
            Scope::Worker(id) => Physical::Worker(handle.core.clone(), id),
            Scope::Helper(id) => Physical::Helper(handle.core.clone(), id),
            Scope::Blocking => Physical::External,
            Scope::BlockOn => Physical::Root,
            Scope::Caller => Physical::Caller(handle.core.clone()),
            #[cfg(feature = "rt")]
            Scope::Driver => Physical::Driver,
            _ => slot
                .as_ref()
                .map_or(Physical::External, |c| c.physical.clone()),
        };
        let previous = slot.replace(Current {
            handle: handle.clone(),
            worker: physical.worker(&handle.core),
            physical,
            depth,
            admission: (matches!(scope, Scope::BlockOn) && handle.core.config.block_on_batching)
                .then(Cell::default),
        });
        (previous, depth)
    });
    Restore {
        previous: Mutex::new(previous),
        depth,
    }
}

// The alternative timer is only available with a stock multi-thread
// scheduler. Its worker already has a Tokio context. Pair each stock poll
// with just the Unslow half of enter(), including nested stock polls.
#[cfg(all(feature = "rt-multi-thread", feature = "time", tokio_unstable))]
pub(crate) fn bridge_driver(
    builder: &mut tokio::runtime::Builder,
) -> Arc<std::sync::OnceLock<std::sync::Weak<Core>>> {
    thread_local! {
        static RESTORE:RefCell<Vec<Option<Restore>>> = const { RefCell::new(Vec::new()) };
    }
    let target = Arc::new(std::sync::OnceLock::<std::sync::Weak<Core>>::new());
    let src = target.clone();
    builder.on_before_task_poll(move |_| {
        let scope = src
            .get()
            .and_then(std::sync::Weak::upgrade)
            .map(|core| install(&Handle { core }, Scope::Driver));
        RESTORE.with_borrow_mut(|v| v.push(scope));
    });
    builder.on_after_task_poll(move |_| {
        let scope = RESTORE.with_borrow_mut(|v| v.pop());
        drop(scope);
    });
    target
}

// An owning Runtime can itself be a thread-local. Do not try to re-enter
// runtime TLS after its destructor has run.
pub(crate) fn closing(handle: &Handle) -> Option<EnterGuard<'_>> {
    CURRENT.try_with(|_| ()).ok()?;
    #[cfg(feature = "rt")]
    if handle.core.driver.is_some()
        && tokio::runtime::Handle::try_current().is_err_and(|e| e.is_thread_local_destroyed())
    {
        return None;
    }
    Some(guard(handle, Scope::Synchronous))
}

#[track_caller]
pub(crate) fn block_in_place<F: FnOnce() -> R, R>(f: F) -> R {
    #[cfg(feature = "rt")]
    assert!(
        !LOCAL.get(),
        "cannot call `block_in_place` from a `current_thread` runtime or from within a `LocalSet`"
    );
    // A different runtime might have been entered on top of the physical
    // worker. Keep that submission context while lending the actual home.
    let current = inspect(|c| (c.physical.clone(), c.handle.clone()));
    let _loan = match current.as_ref().map(|(physical, _)| physical) {
        None | Some(Physical::External | Physical::Root) => None,
        Some(Physical::Worker(home, index)) if home.config.workers > 0 => home.lend(*index, false),
        Some(Physical::Helper(home, index)) => home.lend(*index, true),
        _ => panic!(
            "cannot call `block_in_place` from a `current_thread` runtime or from within a `LocalSet`"
        ),
    };
    let _permit = current.as_ref().and_then(|(physical, handle)| {
        (!matches!(physical, Physical::External)).then(|| guard(handle, Scope::Blocking))
    });
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    let _dump = crate::runtime::dump::blocking();
    // Tokio suspends the task budget on entry. Its worker-local restoration
    // path isn't available on an Unslow worker. Save the *remaining* budget
    // outside that call, including across unwind. The body has no await.
    #[cfg(feature = "rt-multi-thread")]
    {
        let mut section = pin!(tokio::task::unconstrained(async move {
            tokio::task::block_in_place(f)
        }));
        match section
            .as_mut()
            .poll(&mut Context::from_waker(Waker::noop()))
        {
            Poll::Ready(value) => value,
            Poll::Pending => unreachable!("synchronous blocking section"),
        }
    }
    #[cfg(not(feature = "rt-multi-thread"))]
    f()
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
    .unwrap_or_else(|| core.external_owner(next))
}

// Avoid a contended reference-count operation on every nested spawn.
#[track_caller]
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

#[track_caller]
pub(crate) fn assert_can_block() {
    assert!(
        inspect(|c| matches!(c.physical, Physical::External)).unwrap_or(true),
        "Cannot start a runtime from within a runtime. This happens because a function (like `block_on`) attempted to block the current thread while the thread is being used to drive asynchronous tasks. If you are in an async function, use `.await` on the future instead of blocking on it."
    );
}

/// Run a possibly borrowed, non-`Send` future on the calling thread, without
/// installing a runtime. Use `Runtime::block_on` for a spawn and driver context.
/// Panics inside a current-thread runtime, on a worker or on a Tokio driver.
pub fn block_on<F: Future>(future: F) -> F::Output {
    assert_can_block();
    wait(future)
}

#[track_caller]
pub(crate) fn root<F: Future>(handle: &Handle, future: F) -> F::Output {
    assert_can_block();
    let _guard = guard(handle, Scope::BlockOn);
    #[cfg(feature = "rt")]
    if let Some(driver) = &handle.core.driver {
        let mut future = pin!(future);
        return driver.block_on(std::future::poll_fn(|cx| {
            begin_turn();
            future.as_mut().poll(cx)
        }));
    }
    wait(future)
}

fn begin_turn() {
    inspect(|c| {
        if let Some(admission) = &c.admission {
            admission.set(Admission {
                burst: admission.get().issued >= c.handle.core.config.overload,
                ..Admission::default()
            });
        }
    });
}

fn wait<F: Future>(future: F) -> F::Output {
    let notify = Arc::new(Notify {
        thread: thread::current(),
        ready: AtomicBool::new(false),
    });
    let waker = Waker::from(notify.clone());
    let mut context = Context::from_waker(&waker);
    let mut future = pin!(future);
    loop {
        begin_turn();
        if let Poll::Ready(value) = future.as_mut().poll(&mut context) {
            return value;
        }
        while !notify.ready.swap(false, Ordering::Acquire) {
            thread::park();
        }
    }
}
