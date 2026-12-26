//! Spawning, joining, cancellation, and cooperative yielding.

use crate::scheduler::Lane;
use crate::{context, lock};
use std::any::Any;
use std::cell::UnsafeCell;
use std::error::Error;
use std::fmt;
use std::future::{Future, poll_fn};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::pin::Pin;
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering::*};
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll, Wake, Waker};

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
            Some(task) => std::task::ready!(task.poll_result(cx)),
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
            task.detach();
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

pub(crate) trait Runnable: Send + Sync {
    fn run(self: Arc<Self>, lane: usize);
    fn abort(self: Arc<Self>);
    fn close(&self);
    fn finished(&self) -> bool;
}

trait Join<T>: Runnable {
    fn poll_result(&self, cx: &mut Context<'_>) -> Poll<Result<T, JoinError>>;
    fn detach(&self);
}

struct Completion<T> {
    result: Option<Result<T, JoinError>>,
    waiter: Option<Waker>,
    detached: bool,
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
    key: usize,
    completion: Mutex<Completion<F::Output>>,
    future: UnsafeCell<Option<F>>,
}

// SAFETY: the future lives at a stable address in a private Arc. Only the
// exclusive RUNNING claimant touches the cell, never a waker or joiner.
// AcqRel state transitions publish all writes between successive claimants.
// The output and waiter are protected separately by the completion mutex.
unsafe impl<F: Future + Send> Sync for Task<F> where F::Output: Send {}

pub(crate) fn create<F>(
    home: &Arc<Lane>,
    key: usize,
    future: F,
) -> (Arc<dyn Runnable>, JoinHandle<F::Output>)
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    let task = Arc::new(Task {
        state: AtomicU8::new(NOTIFIED),
        owner: AtomicUsize::new(home.id),
        home: home.clone(),
        key,
        completion: Mutex::new(Completion {
            result: None,
            waiter: None,
            detached: false,
        }),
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
    fn notify(self: Arc<Self>, flags: u8) {
        // Every wake participates in the release sequence, including duplicates.
        let old = self.state.fetch_or(NOTIFIED | flags, AcqRel);
        if old & (DONE | NOTIFIED | RUNNING) == 0 {
            self.enqueue(true);
        }
    }

    fn enqueue(self: Arc<Self>, continuation: bool) {
        let owner = self.owner.load(Relaxed);
        self.home.enqueue(owner, self.clone(), continuation);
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
        self.home.retire(self.key);
        let mut completion = lock(&self.completion);
        let mut discarded = None;
        if completion.detached {
            discarded = Some(result);
        } else {
            completion.result = Some(result);
        }
        let waiter = completion.waiter.take();
        self.state.store(DONE, Release);
        drop(completion);
        if let Some(waker) = waiter {
            isolate(|| waker.wake());
        }
        if let Some(value) = discarded {
            isolate(|| drop(value));
        }
    }

    fn suspend(self: Arc<Self>) {
        // A wake concurrent with Pending must either queue the task itself
        // or leave exactly one enqueue for this worker. If close() observed
        // RUNNING it delegated destruction to us, so never just clear CANCEL.
        match self.state.compare_exchange(RUNNING, 0, AcqRel, Acquire) {
            Ok(_) => (),
            Err(s) if s & CANCEL != 0 => self.finish(Err(JoinError(None))),
            Err(_) => {
                if self
                    .state
                    .compare_exchange(RUNNING | NOTIFIED, NOTIFIED, AcqRel, Acquire)
                    .is_ok()
                {
                    self.enqueue(false);
                } else {
                    self.finish(Err(JoinError(None)));
                }
            }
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
        let old = self.state.fetch_or(NOTIFIED, AcqRel);
        if old & (DONE | NOTIFIED | RUNNING) == 0 {
            self.clone().enqueue(true);
        }
    }
}

impl<F> Runnable for Task<F>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn run(self: Arc<Self>, lane: usize) {
        if let Err(s) = self
            .state
            .compare_exchange(NOTIFIED, RUNNING, AcqRel, Acquire)
        {
            if s == NOTIFIED | CANCEL {
                self.close();
            }
            return;
        }
        self.owner.store(lane, Relaxed);
        let result = catch_unwind(AssertUnwindSafe(|| {
            let waker = Waker::from(self.clone());
            let mut cx = Context::from_waker(&waker);
            // SAFETY: the successful CAS uniquely claimed RUNNING. Only the
            // holder of this right may poll or destroy the pinned future.
            let future = unsafe { Pin::new_unchecked(&mut *self.future.get()) };
            future.as_pin_mut().unwrap().poll(&mut cx)
        }));
        match result {
            Ok(Poll::Ready(value)) => self.finish(Ok(value)),
            Ok(Poll::Pending) => self.suspend(),
            Err(payload) => self.finish(Err(JoinError(Some(payload)))),
        }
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
        self.state.load(Acquire) & DONE != 0
    }
}

impl<F> Join<F::Output> for Task<F>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    fn poll_result(&self, cx: &mut Context<'_>) -> Poll<Result<F::Output, JoinError>> {
        // Clone and drop foreign wakers outside locks. Recheck completion
        // after cloning so a concurrent finish cannot lose a wake.
        let mut completion = lock(&self.completion);
        if let Some(result) = completion.result.take() {
            return Poll::Ready(result);
        }
        if completion
            .waiter
            .as_ref()
            .is_some_and(|w| w.will_wake(cx.waker()))
        {
            return Poll::Pending;
        }
        drop(completion);
        let waker = cx.waker().clone();
        let mut completion = lock(&self.completion);
        if let Some(result) = completion.result.take() {
            return Poll::Ready(result);
        }
        let old = completion.waiter.replace(waker);
        drop(completion);
        drop(old);
        Poll::Pending
    }

    fn detach(&self) {
        let mut completion = lock(&self.completion);
        completion.detached = true;
        let result = completion.result.take();
        let waiter = completion.waiter.take();
        drop(completion);
        isolate(|| drop(waiter));
        isolate(|| drop(result));
    }
}
