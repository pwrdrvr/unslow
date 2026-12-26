//! Spawning, joining, cancellation, and cooperative yielding.

mod join_set;
pub use join_set::JoinSet;

/// Run blocking work on the entered Tokio driver's blocking pool. Requires
/// feature `tokio` and a driver context (e.g. `Builder::enable_all`). The
/// returned handle is Tokio's. Started closures cannot be forcibly aborted.
#[cfg(feature = "tokio")]
pub fn spawn_blocking<F, R>(f: F) -> tokio::task::JoinHandle<R>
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
pub fn spawn<F>(future: F) -> JoinHandle<F::Output>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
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
pub struct JoinError(Option<Panic>);

impl JoinError {
    /// The task was aborted or the runtime shut down.
    pub fn is_cancelled(&self) -> bool {
        self.0.is_none()
    }

    /// The task panicked while polling or dropping its future.
    pub fn is_panic(&self) -> bool {
        self.0.is_some()
    }

    /// Return the original panic payload. Panics for a cancelled task.
    pub fn into_panic(self) -> Panic {
        self.0.expect("task did not panic")
    }

    /// Extract a panic payload, returning the error unchanged for cancellation.
    pub fn try_into_panic(self) -> Result<Panic, Self> {
        self.0.ok_or(Self(None))
    }
}

impl fmt::Display for JoinError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.0 {
            None => f.write_str("task cancelled"),
            Some(p) => {
                f.write_str("task panicked")?;
                if let Some(msg) = p.downcast_ref::<&str>() {
                    write!(f, " ({msg})")?;
                } else if let Some(msg) = p.downcast_ref::<String>() {
                    write!(f, " ({msg})")?;
                }
                Ok(())
            }
        }
    }
}
impl fmt::Debug for JoinError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}
impl Error for JoinError {}

/// Awaiting a join handle yields the result or a `JoinError`. Dropping it
/// detaches the task. A pending handle may safely be polled again after losing
/// a `select!` race.
#[must_use = "dropping the handle detaches the task"]
pub struct JoinHandle<T> {
    task: Option<Arc<dyn Join<T>>>,
    consumed: bool,
}

impl<T> JoinHandle<T> {
    /// Request cancellation. A poll already in progress can finish first.
    pub fn abort(&self) {
        if let Some(task) = &self.task {
            task.clone().abort();
        }
    }

    /// Get a clonable cancellation handle with no access to the output.
    pub fn abort_handle(&self) -> AbortHandle {
        AbortHandle(self.task.clone().map(|t| t as Arc<dyn Runnable>))
    }

    /// Whether the task has completed (including cancellation or panic).
    pub fn is_finished(&self) -> bool {
        self.task.as_ref().is_none_or(|task| task.finished())
    }
}

impl<T> fmt::Debug for JoinHandle<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("JoinHandle")
            .field("finished", &self.is_finished())
            .finish()
    }
}

impl<T> Future for JoinHandle<T> {
    type Output = Result<T, JoinError>;

    fn poll(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Self::Output> {
        assert!(!self.consumed, "join handle polled after completion");
        let result = match &self.task {
            // SAFETY: the sole join handle is exclusively borrowed, and
            // has not yet consumed its result.
            Some(task) => std::task::ready!(unsafe { task.poll_result(cx) }),
            None => Err(JoinError(None)),
        };
        self.consumed = true;
        self.task = None;
        Poll::Ready(result)
    }
}

impl<T> Drop for JoinHandle<T> {
    fn drop(&mut self) {
        if let Some(task) = &self.task {
            // SAFETY: dropping the sole, unconsumed join handle.
            unsafe { task.detach() };
        }
    }
}

/// A non-owning right to cancel a task. Dropping this handle has no effect.
#[derive(Clone)]
pub struct AbortHandle(Option<Arc<dyn Runnable>>);

impl AbortHandle {
    /// Request cancellation. A poll already in progress can finish first.
    pub fn abort(&self) {
        if let Some(task) = &self.0 {
            task.clone().abort();
        }
    }
    /// Whether the task has completed.
    pub fn is_finished(&self) -> bool {
        self.0.as_ref().is_none_or(|task| task.finished())
    }
}

pub(crate) fn accepted_or_cancelled<F: Future>(
    submitted: Result<JoinHandle<F::Output>, F>,
) -> JoinHandle<F::Output> {
    submitted.unwrap_or_else(|future| {
        // No scheduler lock or TLS borrow may span a user destructor.
        isolate(|| drop(future));
        JoinHandle {
            task: None,
            consumed: false,
        }
    })
}

pub(crate) type Job = Arc<dyn Runnable>;

pub(crate) trait Runnable: Send + Sync {
    /// Return the existing queue reference if this poll owes a wake.
    fn run(self: Arc<Self>, lane: usize) -> Option<Job>;
    fn abort(self: Arc<Self>);
    fn close(&self);
    fn finished(&self) -> bool;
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
                    isolate(|| waker.wake());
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

struct Task<F: Future> {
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

pub(crate) fn create<F>(home: &Arc<Lane>, future: F) -> (Arc<dyn Runnable>, JoinHandle<F::Output>)
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    let task = Arc::new(Task {
        state: AtomicU8::new(NOTIFIED),
        owner: AtomicUsize::new(home.id),
        home: home.clone(),
        key: AtomicUsize::new(usize::MAX),
        completion: Completion {
            phase: AtomicU8::new(OPEN),
            result: UnsafeCell::new(None),
            waiter: UnsafeCell::new(None),
        },
        future: UnsafeCell::new(Some(future)),
    });
    let join = JoinHandle {
        task: Some(task.clone()),
        consumed: false,
    };
    (task, join)
}

// User-supplied wake/drop callbacks must not terminate an executor thread.
// Even a panic payload's destructor is user code.
fn isolate(f: impl FnOnce()) {
    if let Err(payload) = catch_unwind(AssertUnwindSafe(f))
        && let Err(second) = catch_unwind(AssertUnwindSafe(|| drop(payload)))
    {
        std::mem::forget(second);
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
            self.home.enqueue(owner, self.clone());
        }
    }

    fn finish(&self, mut result: Result<F::Output, JoinError>) {
        let dropped = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: run/close holds RUNNING. Pin::set drops the original
            // future in place, even when it is !Unpin.
            unsafe { Pin::new_unchecked(&mut *self.future.get()) }.set(None);
        }));
        if let Err(payload) = dropped {
            let old = std::mem::replace(&mut result, Err(JoinError(Some(payload))));
            isolate(|| drop(old));
        }
        self.home.retire(self.key.load(Relaxed));
        self.state.store(DONE, Release);
        self.completion.complete(result);
    }

    fn suspend(self: Arc<Self>) -> Option<Job> {
        // Until the first suspension, the queue entry or RUNNING claimant
        // already retains this task. Register before publishing idle so a
        // detached future with no stored waker survives until shutdown.
        let state = self.state.load(Acquire);
        if state == RUNNING && self.key.load(Relaxed) == usize::MAX {
            let Some(key) = self.home.retain(self.clone()) else {
                self.finish(Err(JoinError(None)));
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
            self.finish(Err(JoinError(None)));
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
            // SAFETY: with_waker keeps the referenced Arc alive.
            RawWaker::from(unsafe { &*data.cast::<Arc<T>>() }.clone())
        },
        Self::wake,
        Self::wake,
        |_| {},
    );

    unsafe fn wake(data: *const ()) {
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
        self.owner.store(lane, Relaxed);
        let result = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: the successful CAS uniquely claimed RUNNING. Only the
            // holder of this right may poll or destroy the pinned future.
            let future = unsafe { Pin::new_unchecked(&mut *self.future.get()) };
            Borrowed::with_waker(&self, |waker| {
                future
                    .as_pin_mut()
                    .unwrap()
                    .poll(&mut Context::from_waker(waker))
            })
        }));
        match result {
            Ok(Poll::Ready(value)) => self.finish(Ok(value)),
            Ok(Poll::Pending) => return self.suspend(),
            Err(payload) => self.finish(Err(JoinError(Some(payload)))),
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
            self.finish(Err(JoinError(None)));
        }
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
        // SAFETY: forwarded exclusive JoinHandle access.
        unsafe { self.completion.detach() }
    }
}
