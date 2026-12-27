//! Spawning, joining, cancellation, and cooperative yielding.

mod identity;
pub(crate) use identity::current;
pub use identity::{Id, id, try_id};
pub mod join_set;
pub use join_set::JoinSet;

/// Run a blocking closure on this thread while letting another thread
/// drive pending siblings. The enclosing task remains in its current poll.
///
/// A worker first offers its lane to a reserve. If all are occupied the
/// runtime can start a parked replacement for this explicit request.
/// This does not move the closure, so it can borrow non-`Send` data. On an
/// external thread the closure runs directly. Panics inside a current-thread
/// scheduler or on the I/O driver. A long closure can hold up shutdown.
#[track_caller]
pub fn block_in_place<F: FnOnce() -> R, R>(f: F) -> R {
    context::block_in_place(f)
}
#[cfg(feature = "rt")]
pub use tokio::task::{
    LocalEnterGuard, LocalKey, Unconstrained, consume_budget, coop, futures, unconstrained,
};

#[cfg(feature = "rt")]
mod local;
#[cfg(feature = "rt")]
pub use local::{LocalSet, spawn_local};

/// Run work on the entered runtime's Tokio blocking pool. The
/// returned handle preserves the task identity. Started closures cannot be forcibly aborted.
#[cfg(feature = "rt")]
pub fn spawn_blocking<F, R>(f: F) -> JoinHandle<R>
where
    F: FnOnce() -> R + Send + 'static,
    R: Send + 'static,
{
    crate::Handle::current().spawn_blocking(f)
}

use crate::context;
use crate::scheduler::Lane;
use std::any::Any;
use std::cell::UnsafeCell;
use std::error::Error;
use std::fmt;
use std::future::{Future, poll_fn};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering::*};
use std::task::{Context, Poll, RawWaker, RawWakerVTable, Wake, Waker};

/// Spawn on the current runtime, inheriting the polling worker's owner queue.
/// Panics outside an Unslow runtime context. Use `Handle::spawn` from other threads.
#[track_caller]
pub fn spawn<F>(future: F) -> JoinHandle<F::Output>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    // Instrumentation callbacks may themselves enter a runtime or submit.
    // Avoid holding the CURRENT borrow across them.
    #[cfg(all(feature = "rt", tokio_unstable))]
    if let Some(handle) = context::observed_handle() {
        return handle.spawn(future);
    }
    let result = context::with_current(|handle, worker| handle.core.submit(worker, future));
    accepted_or_cancelled(result)
}

/// Return to the queue once. Other runnable work gets a chance to run.
pub async fn yield_now() {
    let mut yielded = false;
    poll_fn(|cx| {
        if yielded {
            Poll::Ready(())
        } else {
            yielded = true;
            cx.waker().wake_by_ref();
            Poll::Pending
        }
    })
    .await
}

type Panic = Box<dyn Any + Send + 'static>;

/// Failure to produce a task result.
pub struct JoinError(Box<Failure>);

// The success path carries only a pointer for the error case. Payloads may
// be Send but not Sync. They are shared only for formatting.
struct Failure {
    id: Id,
    panic: Option<std::sync::Mutex<Panic>>,
}

impl JoinError {
    fn cancelled(id: Id) -> Self {
        Self(Box::new(Failure { id, panic: None }))
    }

    fn panicked(id: Id, payload: Panic) -> Self {
        Self(Box::new(Failure {
            id,
            panic: Some(std::sync::Mutex::new(payload)),
        }))
    }

    #[cfg(feature = "rt")]
    fn driver(error: tokio::task::JoinError) -> Self {
        let id = Id::driver(error.id());
        match error.try_into_panic() {
            Ok(payload) => Self::panicked(id, payload),
            Err(_) => Self::cancelled(id),
        }
    }

    /// ID of the task which failed.
    pub fn id(&self) -> Id {
        self.0.id
    }

    /// The task was aborted or the runtime shut down.
    pub fn is_cancelled(&self) -> bool {
        self.0.panic.is_none()
    }

    /// The task panicked while polling or dropping its future.
    pub fn is_panic(&self) -> bool {
        self.0.panic.is_some()
    }

    /// Return the original panic payload. Panics for a cancelled task.
    #[track_caller]
    pub fn into_panic(self) -> Panic {
        self.try_into_panic().expect("task did not panic")
    }

    /// Extract a panic payload, returning the error unchanged for cancellation.
    pub fn try_into_panic(self) -> Result<Panic, Self> {
        match self.0.panic {
            Some(p) => Ok(p.into_inner().unwrap_or_else(|e| e.into_inner())),
            None => Err(self),
        }
    }

    fn message(&self) -> Option<String> {
        // Do not invoke arbitrary format callbacks with the payload locked.
        let p = crate::lock(self.0.panic.as_ref()?);
        p.downcast_ref::<&str>()
            .map(|s| s.to_string())
            .or_else(|| p.downcast_ref::<String>().cloned())
    }
}

impl fmt::Display for JoinError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.0.panic {
            None => write!(f, "task {} was cancelled", self.id()),
            Some(_) => {
                write!(f, "task {} panicked", self.id())?;
                if let Some(msg) = self.message() {
                    write!(f, " with message \"{msg}\"")?;
                }
                Ok(())
            }
        }
    }
}

impl fmt::Debug for JoinError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.is_cancelled() {
            return write!(f, "JoinError::Cancelled(Id({}))", self.id());
        }
        write!(f, "JoinError::Panic(Id({})", self.id())?;
        if let Some(msg) = self.message() {
            write!(f, ", {msg:?}")?;
        }
        f.write_str(", ...)")
    }
}
impl Error for JoinError {}

impl From<JoinError> for std::io::Error {
    fn from(error: JoinError) -> Self {
        std::io::Error::other(if error.is_cancelled() {
            "background task was cancelled"
        } else {
            "background task panicked"
        })
    }
}

enum Source<T> {
    Owner(Arc<dyn Join<T>>),
    #[cfg(feature = "rt")]
    Driver(tokio::task::JoinHandle<T>),
    Rejected(Id),
    Done(Id),
}

/// Awaiting a join handle yields the result or a `JoinError`. Dropping it
/// detaches the task. A pending handle may safely be polled again after losing
/// a `select!` race.
#[must_use = "dropping the handle detaches the task"]
pub struct JoinHandle<T> {
    task: Source<T>,
}

// The exclusive result slot survives a panic while cloning the waiter. The
// join handle never exposes a mutable reference to the underlying future.
impl<T> std::panic::UnwindSafe for JoinHandle<T> {}
impl<T> std::panic::RefUnwindSafe for JoinHandle<T> {}

impl<T> JoinHandle<T> {
    #[cfg(feature = "rt")]
    pub(crate) fn driver(handle: tokio::task::JoinHandle<T>) -> Self {
        Self {
            task: Source::Driver(handle),
        }
    }

    pub(crate) fn rejected<F>(value: F) -> Self {
        let id = Id::next();
        let _task = identity::enter(id);
        // No scheduler lock or TLS borrow may span a user destructor.
        isolate(|| drop(value));
        Self {
            task: Source::Rejected(Id::owner(id)),
        }
    }

    /// ID of the spawned task. Remains available after joining.
    pub fn id(&self) -> Id {
        match &self.task {
            Source::Owner(t) => Id::owner(t.id()),
            #[cfg(feature = "rt")]
            Source::Driver(t) => Id::driver(t.id()),
            Source::Rejected(id) | Source::Done(id) => *id,
        }
    }

    /// Request cancellation. A poll already in progress can finish first.
    pub fn abort(&self) {
        match &self.task {
            Source::Owner(t) => t.clone().abort(),
            #[cfg(feature = "rt")]
            Source::Driver(t) => t.abort(),
            _ => {}
        }
    }

    /// Get a clonable cancellation handle with no access to the output.
    pub fn abort_handle(&self) -> AbortHandle {
        AbortHandle(match &self.task {
            Source::Owner(t) => Abort::Owner(t.clone()),
            #[cfg(feature = "rt")]
            Source::Driver(t) => Abort::Driver(t.abort_handle()),
            Source::Rejected(id) | Source::Done(id) => Abort::Done(*id),
        })
    }

    /// Whether the task has completed (including cancellation or panic).
    pub fn is_finished(&self) -> bool {
        match &self.task {
            Source::Owner(t) => t.finished(),
            #[cfg(feature = "rt")]
            Source::Driver(t) => t.is_finished(),
            _ => true,
        }
    }
}

impl<T> fmt::Debug for JoinHandle<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("JoinHandle")
            .field("id", &self.id())
            .field("finished", &self.is_finished())
            .finish()
    }
}

impl<T> Future for JoinHandle<T> {
    type Output = Result<T, JoinError>;

    fn poll(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Self::Output> {
        let (id, result) = match &mut self.task {
            Source::Owner(task) => {
                // SAFETY: the sole join handle is exclusively borrowed, and
                // has not yet consumed its result.
                let value = std::task::ready!(unsafe { task.poll_result(cx) });
                (Id::owner(task.id()), value)
            }
            #[cfg(feature = "rt")]
            Source::Driver(task) => {
                let id = Id::driver(task.id());
                let value = std::task::ready!(Pin::new(task).poll(cx));
                (id, value.map_err(JoinError::driver))
            }
            Source::Rejected(id) => (*id, Err(JoinError::cancelled(*id))),
            Source::Done(_) => panic!("join handle polled after completion"),
        };
        self.task = Source::Done(id);
        Poll::Ready(result)
    }
}

impl<T> Drop for JoinHandle<T> {
    fn drop(&mut self) {
        if let Source::Owner(task) = &self.task {
            // SAFETY: dropping the sole, unconsumed join handle.
            unsafe { task.detach() };
        }
    }
}

#[derive(Clone)]
enum Abort {
    Owner(Arc<dyn Runnable>),
    #[cfg(feature = "rt")]
    Driver(tokio::task::AbortHandle),
    Done(Id),
}

/// A right to cancel a task. Dropping this handle has no effect.
#[derive(Clone)]
pub struct AbortHandle(Abort);

impl fmt::Debug for AbortHandle {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("AbortHandle")
            .field("id", &self.id())
            .finish()
    }
}

impl AbortHandle {
    /// ID of the associated task.
    pub fn id(&self) -> Id {
        match &self.0 {
            Abort::Owner(t) => Id::owner(t.id()),
            #[cfg(feature = "rt")]
            Abort::Driver(t) => Id::driver(t.id()),
            Abort::Done(id) => *id,
        }
    }

    /// Request cancellation. A poll already in progress can finish first.
    pub fn abort(&self) {
        match &self.0 {
            Abort::Owner(t) => t.clone().abort(),
            #[cfg(feature = "rt")]
            Abort::Driver(t) => t.abort(),
            Abort::Done(_) => {}
        }
    }

    /// Whether the task has completed.
    pub fn is_finished(&self) -> bool {
        match &self.0 {
            Abort::Owner(t) => t.finished(),
            #[cfg(feature = "rt")]
            Abort::Driver(t) => t.is_finished(),
            Abort::Done(_) => true,
        }
    }
}

pub(crate) fn accepted_or_cancelled<F: Future>(
    submitted: Result<JoinHandle<F::Output>, F>,
) -> JoinHandle<F::Output> {
    submitted.unwrap_or_else(JoinHandle::rejected)
}

pub(crate) type Job = Arc<dyn Runnable>;

pub(crate) trait Runnable: Send + Sync {
    /// Return the existing queue reference if this poll owes a wake.
    fn run(self: Arc<Self>, lane: usize) -> Option<Job>;
    fn abort(self: Arc<Self>);
    fn close(&self);
    fn finished(&self) -> bool;
    fn id(&self) -> std::num::NonZeroU64;
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    fn request_trace(self: Arc<Self>) -> Option<crate::runtime::dump::Response>;
}

trait Join<T>: Runnable {
    /// # Safety
    /// Only the exclusively borrowed JoinHandle may call these methods.
    /// Neither may be called after Ready or detach.
    unsafe fn poll_result(&self, cx: &mut Context<'_>) -> Poll<Result<T, JoinError>>;
    unsafe fn detach(&self);
}

// One producer (the RUNNING claimant) and one consumer (the JoinHandle).
// OPEN: the consumer owns the waiter slot. WAITING: the first to change
// it (repoll, detach or complete) takes the published waiter.
// READY: the producer has published the result. If DETACHED came first,
// the producer itself disposes of it. Otherwise the consumer takes it.
const OPEN: u8 = 0;
const WAITING: u8 = 1;
const READY: u8 = 2;
const DETACHED: u8 = 4;

struct Completion<T> {
    phase: AtomicU8,
    result: UnsafeCell<Option<Result<T, JoinError>>>,
    waiter: UnsafeCell<Option<Waker>>,
}

impl<T> Completion<T> {
    fn complete(&self, value: Result<T, JoinError>) {
        // SAFETY: the sole producer owns result until the release swap.
        unsafe { *self.result.get() = Some(value) };
        match self.phase.swap(READY, AcqRel) {
            WAITING => {
                // SAFETY: acquired the published waiter before detach or repoll.
                let waiter = unsafe { (*self.waiter.get()).take() };
                if let Some(waker) = waiter {
                    signal(waker);
                }
            }
            OPEN => {}
            _ => {
                // SAFETY: detached first. The consumer cannot touch result.
                let result = unsafe { (*self.result.get()).take() };
                isolate(|| drop(result));
            }
        }
    }

    // Caller holds the exclusive, unconsumed join handle.
    unsafe fn poll(&self, cx: &mut Context<'_>) -> Poll<Result<T, JoinError>> {
        let phase = self.phase.load(Acquire);
        if phase == OPEN
            || (phase == WAITING
                && self
                    .phase
                    .compare_exchange(WAITING, OPEN, Acquire, Acquire)
                    .is_ok())
        {
            // SAFETY: OPEN grants us the waiter slot even if complete()
            // publishes READY in the meantime. Remove the old waker before
            // calling foreign code, which may panic or trigger completion.
            let slot = unsafe { &mut *self.waiter.get() };
            let waker = match slot.take() {
                Some(w) if w.will_wake(cx.waker()) => w,
                old => {
                    isolate(|| drop(old));
                    cx.waker().clone()
                }
            };
            *slot = Some(waker);
            if self
                .phase
                .compare_exchange(OPEN, WAITING, Release, Acquire)
                .is_ok()
            {
                return Poll::Pending;
            }
            // Completion won against OPEN, so it left the waiter to us.
            let unused = slot.take();
            isolate(|| drop(unused));
        }
        // SAFETY: observed READY with acquire (load or failed CAS). Only
        // the joiner owns the result, independently of the waiter.
        Poll::Ready(unsafe { (*self.result.get()).take().unwrap() })
    }

    // Caller is dropping the exclusive, unconsumed join handle.
    unsafe fn detach(&self) {
        match self.phase.fetch_or(DETACHED, AcqRel) {
            WAITING => {
                // SAFETY: completion will observe DETACHED and skip the waiter.
                let waiter = unsafe { (*self.waiter.get()).take() };
                isolate(|| drop(waiter));
            }
            READY => {
                // SAFETY: acquired the result published by complete().
                let result = unsafe { (*self.result.get()).take() };
                isolate(|| drop(result));
            }
            _ => {}
        }
    }
}

// A task has at most one queue entry and a single owner of the poll right.
// 0 = pending, NOTIFIED = queued, RUNNING = polling, RUNNING | NOTIFIED =
// polling with one wake owed. Cancellation includes a wake. DONE is terminal
// even if later wake/abort calls set additional bits.
const RUNNING: u8 = 1;
const NOTIFIED: u8 = 2;
const CANCEL: u8 = 4;
const DONE: u8 = 8;

pub(crate) struct Submission<F> {
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    site: &'static std::panic::Location<'static>,
    pub(crate) future: F,
    id: std::num::NonZeroU64,
    #[cfg(all(feature = "rt", tokio_unstable))]
    trace: Option<Box<crate::runtime::inspection::Trace>>,
}

impl<F> Submission<F> {
    #[cfg_attr(all(feature = "rt", tokio_unstable), track_caller)]
    pub(crate) fn new(
        future: F,
        #[cfg(all(feature = "rt", tokio_unstable))] recorder: Option<
            &Arc<crate::runtime::inspection::Recorder>,
        >,
    ) -> Self {
        let id = Id::next();
        Self {
            future,
            #[cfg(all(tokio_unstable, feature = "taskdump"))]
            site: std::panic::Location::caller(),
            id,
            #[cfg(all(feature = "rt", tokio_unstable))]
            trace: {
                let at = std::panic::Location::caller();
                recorder.map(|r| crate::runtime::inspection::Trace::start(r, Id::owner(id), at))
            },
        }
    }
}

struct Task<F: Future> {
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    site: &'static std::panic::Location<'static>,
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    dump: Arc<crate::runtime::dump::Slot>,
    #[cfg(all(feature = "rt", tokio_unstable))]
    trace: Option<Box<crate::runtime::inspection::Trace>>,
    id: std::num::NonZeroU64,
    state: AtomicU8,
    owner: AtomicUsize,
    home: Arc<Lane>,
    key: AtomicUsize,
    completion: Completion<F::Output>,
    future: UnsafeCell<Option<F>>,
}

// SAFETY: the future lives at a stable address in a private Arc. Only the
// exclusive RUNNING claimant touches the cell, never a waker or joiner.
// AcqRel state transitions publish all writes between successive claimants.
// Completion transfers its two disjoint cells independently via phase.
unsafe impl<F: Future + Send> Sync for Task<F> where F::Output: Send {}

pub(crate) fn create<F>(
    home: &Arc<Lane>,
    submission: Submission<F>,
) -> (Arc<dyn Runnable>, JoinHandle<F::Output>)
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    let task = Arc::new(Task {
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        site: submission.site,
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        dump: Arc::default(),
        id: submission.id,
        #[cfg(all(feature = "rt", tokio_unstable))]
        trace: submission.trace,
        state: AtomicU8::new(NOTIFIED),
        owner: AtomicUsize::new(home.id),
        home: home.clone(),
        key: AtomicUsize::new(usize::MAX),
        completion: Completion {
            phase: AtomicU8::new(OPEN),
            result: UnsafeCell::new(None),
            waiter: UnsafeCell::new(None),
        },
        future: UnsafeCell::new(Some(submission.future)),
    });
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    home.catalog.insert(task.id, &task);
    let join = JoinHandle {
        task: Source::Owner(task.clone()),
    };
    (task, join)
}

// User-supplied wake/drop callbacks must not terminate an executor thread.
// Even a panic payload's destructor is user code.
pub(crate) fn isolate(f: impl FnOnce()) {
    if let Err(payload) = catch_unwind(AssertUnwindSafe(f))
        && let Err(second) = catch_unwind(AssertUnwindSafe(|| drop(payload)))
    {
        std::mem::forget(second);
    }
}

// A consuming wake can drop the last Arc *while* its callback unwinds.
// When both operations panic that aborts the process before catch_unwind
// can regain control. Keep the waker alive until the first unwind is over.
fn signal(waker: Waker) {
    isolate(|| waker.wake_by_ref());
    isolate(|| drop(waker));
}

// A task that panics must run its destructors during the original unwind.
// Delaying the drop until after catch_unwind hides thread::panicking() from
// poison guards. Catch a second panic here, retaining the poll's payload.
struct PollGuard<'a, F>(Pin<&'a mut Option<F>>);

impl<F> Drop for PollGuard<'_, F> {
    fn drop(&mut self) {
        isolate(|| self.0.set(None));
    }
}

impl<F> Task<F>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn notify(self: &Arc<Self>, flags: u8) {
        // Every wake participates in the release sequence, including duplicates.
        let old = self.state.fetch_or(NOTIFIED | flags, AcqRel);
        if old & (DONE | NOTIFIED | RUNNING) == 0 {
            let owner = self.owner.load(Relaxed);
            self.home.enqueue(owner, self.clone(), flags == 0);
        }
    }

    fn finish(&self, mut result: Result<F::Output, JoinError>) {
        let dropped = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: run/close holds RUNNING. Pin::set drops the original
            // future in place, even when it is !Unpin.
            unsafe { Pin::new_unchecked(&mut *self.future.get()) }.set(None);
        }));
        if let Err(payload) = dropped {
            let old = std::mem::replace(
                &mut result,
                Err(JoinError::panicked(Id::owner(self.id), payload)),
            );
            isolate(|| drop(old));
        }
        self.home.retire(self.key.load(Relaxed));
        self.state.store(DONE, Release);
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        {
            self.home.catalog.remove(self.id);
            self.dump.close();
        }
        #[cfg(all(feature = "rt", tokio_unstable))]
        if matches!(&result, Err(e) if e.is_panic()) {
            self.home.task_panicked();
        }
        #[cfg(all(feature = "rt", tokio_unstable))]
        if let Some(trace) = &self.trace {
            trace.terminate();
        }
        self.completion.complete(result);
    }

    fn suspend(self: Arc<Self>) -> Option<Job> {
        // Until the first suspension, the queue entry or RUNNING claimant
        // already retains this task. Register before publishing idle so a
        // detached future with no stored waker survives until shutdown.
        let state = self.state.load(Acquire);
        if state == RUNNING && self.key.load(Relaxed) == usize::MAX {
            let Some(key) = self.home.retain(self.clone()) else {
                self.finish(Err(JoinError::cancelled(Id::owner(self.id))));
                return None;
            };
            self.key.store(key, Relaxed);
        }
        // A wake concurrent with Pending must either queue the task itself
        // or leave exactly one enqueue for this worker. If close() observed
        // RUNNING it delegated destruction to us, so never just clear CANCEL.
        if state == RUNNING
            && self
                .state
                .compare_exchange(RUNNING, 0, AcqRel, Acquire)
                .is_ok()
        {
            return None;
        }
        if self
            .state
            .compare_exchange(RUNNING | NOTIFIED, NOTIFIED, AcqRel, Acquire)
            .is_ok()
        {
            Some(self)
        } else {
            self.finish(Err(JoinError::cancelled(Id::owner(self.id))));
            None
        }
    }
}

impl<F> Wake for Task<F>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn wake(self: Arc<Self>) {
        self.notify(0);
    }
    fn wake_by_ref(self: &Arc<Self>) {
        self.notify(0);
    }
}

// The original waker borrows the worker's Arc for just one poll. Clones
// use the standard owned Arc vtable and can outlive the poll on any thread.
struct Borrowed<T>(std::marker::PhantomData<T>);

impl<T: Wake + Send + Sync + 'static> Borrowed<T> {
    const VTABLE: RawWakerVTable = RawWakerVTable::new(
        |data| {
            #[cfg(all(tokio_unstable, feature = "taskdump"))]
            crate::runtime::dump::capture(data);
            // SAFETY: with_waker keeps the referenced Arc alive.
            RawWaker::from(unsafe { &*data.cast::<Arc<T>>() }.clone())
        },
        Self::wake,
        Self::wake,
        |_| {},
    );

    unsafe fn wake(data: *const ()) {
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        crate::runtime::dump::capture(data);
        // SAFETY: as for clone. The borrowed waker owns no reference.
        unsafe { &*data.cast::<Arc<T>>() }.wake_by_ref();
    }

    fn with_waker<R>(task: &Arc<T>, f: impl FnOnce(&Waker) -> R) -> R {
        // SAFETY: task is immovably borrowed until the waker is dropped.
        // Only a shared reference escapes to f. Both callbacks can also
        // run on scoped threads since Arc<T> is Sync.
        let waker = unsafe { Waker::new(std::ptr::from_ref(task).cast(), &Self::VTABLE) };
        f(&waker)
    }
}

impl<F> Runnable for Task<F>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn run(self: Arc<Self>, lane: usize) -> Option<Job> {
        if let Err(s) = self
            .state
            .compare_exchange(NOTIFIED, RUNNING, AcqRel, Acquire)
        {
            if s == NOTIFIED | CANCEL {
                self.close();
            }
            return None;
        }
        let _current = identity::enter(self.id);
        self.owner.store(lane, Relaxed);
        #[cfg(all(feature = "rt", tokio_unstable))]
        let start = self.trace.as_ref().and_then(|t| t.before());
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        let probe = crate::runtime::dump::Scope::begin::<F>(
            &self.dump,
            std::ptr::from_ref(&self).cast(),
            self.site,
        );
        let result = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: the successful CAS uniquely claimed RUNNING. Only the
            // holder of this right may poll or destroy the pinned future.
            let mut guard = PollGuard(unsafe { Pin::new_unchecked(&mut *self.future.get()) });
            let output = Borrowed::with_waker(&self, |waker| {
                guard
                    .0
                    .as_mut()
                    .as_pin_mut()
                    .unwrap()
                    .poll(&mut Context::from_waker(waker))
            });
            // The guard borrows the slot only. On a normal return the
            // existing finish/suspend path owns destruction or retention.
            std::mem::forget(guard);
            output
        }));
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        drop(probe);
        #[cfg(all(feature = "rt", tokio_unstable))]
        if let Some(trace) = &self.trace {
            trace.after(start);
        }
        match result {
            Ok(Poll::Ready(value)) => self.finish(Ok(value)),
            Ok(Poll::Pending) => return self.suspend(),
            Err(payload) => self.finish(Err(JoinError::panicked(Id::owner(self.id), payload))),
        }
        None
    }

    fn abort(self: Arc<Self>) {
        self.notify(CANCEL);
    }

    fn close(&self) {
        // Shutdown can race a queue entry, an in-flight poll, or an idle
        // future. Only the first successful claimant can drop the future.
        let old = self.state.fetch_or(CANCEL | RUNNING, AcqRel);
        if old & (DONE | RUNNING) == 0 {
            let _current = identity::enter(self.id);
            self.finish(Err(JoinError::cancelled(Id::owner(self.id))));
        }
    }

    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    fn request_trace(self: Arc<Self>) -> Option<crate::runtime::dump::Response> {
        let response = self.dump.request()?;
        // Use the ordinary notification protocol. Polling a job on the
        // caller's stack here would violate ownership and task identity.
        self.notify(0);
        Some(response)
    }

    fn id(&self) -> std::num::NonZeroU64 {
        self.id
    }

    fn finished(&self) -> bool {
        self.completion.phase.load(Acquire) & READY != 0
    }
}

impl<F> Join<F::Output> for Task<F>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    unsafe fn poll_result(&self, cx: &mut Context<'_>) -> Poll<Result<F::Output, JoinError>> {
        // SAFETY: forwarded exclusive JoinHandle access.
        unsafe { self.completion.poll(cx) }
    }

    unsafe fn detach(&self) {
        let _current = identity::enter(self.id);
        // SAFETY: forwarded exclusive JoinHandle access.
        unsafe { self.completion.detach() }
    }
}
