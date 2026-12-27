//! Collect Unslow tasks in completion order.
use super::{AbortHandle, Id, JoinError, JoinHandle, isolate};
use crate::{Handle, lock};
use std::collections::VecDeque;
use std::future::{Future, poll_fn};
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll, Wake, Waker};

#[derive(Default)]
struct Completions {
    ready: VecDeque<usize>,
    waiter: Option<Waker>,
}

struct Signal {
    completions: Arc<Mutex<Completions>>,
    index: usize,
}

impl Wake for Signal {
    fn wake(self: Arc<Self>) {
        self.wake_by_ref();
    }
    fn wake_by_ref(self: &Arc<Self>) {
        let waiter = {
            let mut completions = lock(&self.completions);
            completions.ready.push_back(self.index);
            completions.waiter.take()
        };
        if let Some(waiter) = waiter {
            super::signal(waiter);
        }
    }
}

enum Entry<T> {
    Running(JoinHandle<T>),
    // Only used if completion beat the registration poll. Keep the common
    // slot small even when T is large.
    Finished(Id, Box<Mutex<Result<T, JoinError>>>),
}

/// An unordered collection of Unslow tasks with a completion queue.
/// Each completion signals its own slot, without scanning pending tasks.
/// Dropping the set requests cancellation of all remaining tasks.
///
/// ```
/// let rt = unslow::Builder::new_multi_thread().worker_threads(2).build()?;
/// rt.block_on(async {
///     let mut set = unslow::task::JoinSet::new();
///     for n in 0..8 {
///         set.spawn(async move { n * n });
///     }
///     let mut sum = 0;
///     while let Some(job) = set.join_next().await {
///         sum += job.unwrap();
///     }
///     assert_eq!(sum, 140);
/// });
/// # Ok::<(), std::io::Error>(())
/// ```
pub struct JoinSet<T> {
    slots: Vec<Option<Entry<T>>>,
    free: Vec<usize>,
    completions: Arc<Mutex<Completions>>,
}

impl<T> Default for JoinSet<T> {
    fn default() -> Self {
        Self::new()
    }
}

impl<T> JoinSet<T> {
    /// Create an empty set.
    pub fn new() -> Self {
        Self {
            slots: Vec::new(),
            free: Vec::new(),
            completions: Arc::default(),
        }
    }

    /// Number of tasks whose results have not yet been joined.
    pub fn len(&self) -> usize {
        self.slots.len() - self.free.len()
    }

    /// Whether all results have been joined.
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Spawn on the current Unslow runtime, inheriting the current owner.
    #[cfg_attr(all(feature = "tokio", tokio_unstable), track_caller)]
    pub fn spawn<F>(&mut self, task: F) -> AbortHandle
    where
        F: Future<Output = T> + Send + 'static,
        T: Send + 'static,
    {
        self.insert(super::spawn(task))
    }

    /// Spawn on an explicit Unslow runtime.
    #[cfg_attr(all(feature = "tokio", tokio_unstable), track_caller)]
    pub fn spawn_on<F>(&mut self, task: F, handle: &Handle) -> AbortHandle
    where
        F: Future<Output = T> + Send + 'static,
        T: Send + 'static,
    {
        self.insert(handle.spawn(task))
    }

    /// Start a closure on the entered runtime's blocking pool.
    #[cfg(feature = "tokio")]
    #[track_caller]
    pub fn spawn_blocking<F>(&mut self, f: F) -> AbortHandle
    where
        F: FnOnce() -> T + Send + 'static,
        T: Send + 'static,
    {
        self.insert(super::spawn_blocking(f))
    }

    /// Start a closure on the given runtime's blocking pool.
    #[cfg(feature = "tokio")]
    pub fn spawn_blocking_on<F>(&mut self, f: F, handle: &Handle) -> AbortHandle
    where
        F: FnOnce() -> T + Send + 'static,
        T: Send + 'static,
    {
        self.insert(handle.spawn_blocking(f))
    }

    /// Submit a local task to the entered local set.
    #[cfg(feature = "tokio")]
    #[track_caller]
    pub fn spawn_local<F>(&mut self, task: F) -> AbortHandle
    where
        F: Future<Output = T> + 'static,
        T: 'static,
    {
        self.insert(super::spawn_local(task))
    }

    /// Submit a local task to a particular local set.
    #[cfg(feature = "tokio")]
    pub fn spawn_local_on<F>(&mut self, task: F, local: &super::LocalSet) -> AbortHandle
    where
        F: Future<Output = T> + 'static,
        T: 'static,
    {
        self.insert(local.spawn_local(task))
    }

    // Register the task's completion only. A budget-induced Pending from
    // Tokio's handle would represent an unrelated wake on this same slot.
    fn poll_handle(task: &mut JoinHandle<T>, waker: &Waker) -> Poll<Result<T, JoinError>> {
        #[cfg(feature = "tokio")]
        if matches!(task.task, super::Source::Driver(_)) {
            return Pin::new(&mut tokio::task::unconstrained(task))
                .poll(&mut Context::from_waker(waker));
        }
        Pin::new(task).poll(&mut Context::from_waker(waker))
    }

    fn insert(&mut self, mut task: JoinHandle<T>) -> AbortHandle {
        let abort = task.abort_handle();
        let index = self.free.pop().unwrap_or_else(|| {
            self.slots.push(None);
            self.slots.len() - 1
        });
        let signal = Arc::new(Signal {
            completions: self.completions.clone(),
            index,
        });
        let waker = Waker::from(signal);
        // Unslow's join handle signals exactly once, after publishing its
        // result. This polls only the handle, never the supplied future.
        self.slots[index] = Some(match Self::poll_handle(&mut task, &waker) {
            Poll::Pending => Entry::Running(task),
            Poll::Ready(value) => {
                waker.wake();
                Entry::Finished(task.id(), Box::new(Mutex::new(value)))
            }
        });
        abort
    }

    fn take(&mut self, index: usize) -> Result<(Id, T), JoinError> {
        let item = self.slots[index].take().expect("duplicate completion");
        self.free.push(index);
        match item {
            Entry::Finished(id, value) => value
                .into_inner()
                .unwrap_or_else(|e| e.into_inner())
                .map(|v| (id, v)),
            Entry::Running(mut task) => match Self::poll_handle(&mut task, Waker::noop()) {
                Poll::Ready(value) => value.map(|v| (task.id(), v)),
                Poll::Pending => unreachable!("completion notification preceded its result"),
            },
        }
    }

    /// Take one completed result if available.
    pub fn try_join_next(&mut self) -> Option<Result<T, JoinError>> {
        self.try_join_next_with_id().map(|r| r.map(|(_, v)| v))
    }

    /// Take a completed result with its task ID if one is available.
    pub fn try_join_next_with_id(&mut self) -> Option<Result<(Id, T), JoinError>> {
        let index = lock(&self.completions).ready.pop_front()?;
        Some(self.take(index))
    }

    /// Poll for the next completion. An empty set returns `Ready(None)`.
    pub fn poll_join_next(&mut self, cx: &mut Context<'_>) -> Poll<Option<Result<T, JoinError>>> {
        self.poll_join_next_with_id(cx)
            .map(|o| o.map(|r| r.map(|(_, v)| v)))
    }

    /// Poll for a completion, retaining the ID of the finished task.
    pub fn poll_join_next_with_id(
        &mut self,
        cx: &mut Context<'_>,
    ) -> Poll<Option<Result<(Id, T), JoinError>>> {
        if self.is_empty() {
            return Poll::Ready(None);
        }
        #[cfg(feature = "tokio")]
        let budget = std::task::ready!(tokio::task::coop::poll_proceed(cx));
        if let Some(result) = self.try_join_next_with_id() {
            #[cfg(feature = "tokio")]
            budget.made_progress();
            return Poll::Ready(Some(result));
        }
        let waiter = cx.waker().clone();
        let mut completions = lock(&self.completions);
        if let Some(index) = completions.ready.pop_front() {
            drop(completions);
            isolate(|| drop(waiter));
            #[cfg(feature = "tokio")]
            budget.made_progress();
            Poll::Ready(Some(self.take(index)))
        } else {
            let old = completions.waiter.replace(waiter);
            drop(completions);
            isolate(|| drop(old));
            Poll::Pending
        }
    }

    /// Await one result in completion order. Cancel-safe in `select!`.
    pub async fn join_next(&mut self) -> Option<Result<T, JoinError>> {
        poll_fn(|cx| self.poll_join_next(cx)).await
    }

    /// Await one completion, returning the task ID with the output.
    pub async fn join_next_with_id(&mut self) -> Option<Result<(Id, T), JoinError>> {
        poll_fn(|cx| self.poll_join_next_with_id(cx)).await
    }

    /// Collect successful results in completion order. Resume any task panic
    /// or panic on cancellation. Dropping the set aborts the remaining tasks.
    pub async fn join_all(mut self) -> Vec<T> {
        let mut values = Vec::with_capacity(self.len());
        while let Some(result) = self.join_next().await {
            match result {
                Ok(v) => values.push(v),
                Err(e) if e.is_panic() => std::panic::resume_unwind(e.into_panic()),
                Err(e) => panic!("{e}"),
            }
        }
        values
    }

    /// Request cancellation without removing results from the set.
    pub fn abort_all(&mut self) {
        for item in self.slots.iter().flatten() {
            if let Entry::Running(task) = item {
                task.abort();
            }
        }
    }

    /// Detach all tasks. They continue running. The new queue is disjoint
    /// from any notification racing the removal of a detached task.
    pub fn detach_all(&mut self) {
        let old = std::mem::take(&mut self.completions);
        self.free.clear();
        for item in self.slots.drain(..) {
            isolate(|| drop(item));
        }
        isolate(|| drop(old));
    }

    /// Request cancellation, then join and discard every remaining result.
    pub async fn shutdown(&mut self) {
        self.abort_all();
        while let Some(result) = self.join_next().await {
            isolate(|| drop(result));
        }
    }
}

impl<T> Drop for JoinSet<T> {
    fn drop(&mut self) {
        self.abort_all();
        for item in self.slots.drain(..) {
            isolate(|| drop(item));
        }
        let waiter = lock(&self.completions).waiter.take();
        isolate(|| drop(waiter));
    }
}

impl<F, T> Extend<F> for JoinSet<T>
where
    F: Future<Output = T> + Send + 'static,
    T: Send + 'static,
{
    fn extend<I: IntoIterator<Item = F>>(&mut self, jobs: I) {
        for job in jobs {
            self.spawn(job);
        }
    }
}

impl<F, T> FromIterator<F> for JoinSet<T>
where
    F: Future<Output = T> + Send + 'static,
    T: Send + 'static,
{
    fn from_iter<I: IntoIterator<Item = F>>(jobs: I) -> Self {
        let mut set = Self::new();
        set.extend(jobs);
        set
    }
}

impl<T> std::fmt::Debug for JoinSet<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("JoinSet").field("len", &self.len()).finish()
    }
}
