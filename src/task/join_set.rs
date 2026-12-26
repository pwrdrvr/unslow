use super::{AbortHandle, JoinError, JoinHandle, isolate};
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
        let waiter = {
            let mut completions = lock(&self.completions);
            completions.ready.push_back(self.index);
            completions.waiter.take()
        };
        if let Some(waiter) = waiter {
            isolate(|| waiter.wake());
        }
    }
}

enum Entry<T> {
    Running(JoinHandle<T>),
    // Only used if completion beat the registration poll. Keep the common
    // slot small even when T is large.
    Finished(Box<Result<T, JoinError>>),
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
    pub fn spawn<F>(&mut self, task: F) -> AbortHandle
    where
        F: Future<Output = T> + Send + 'static,
        T: Send + 'static,
    {
        self.insert(super::spawn(task))
    }

    /// Spawn on an explicit Unslow runtime.
    pub fn spawn_on<F>(&mut self, task: F, handle: &Handle) -> AbortHandle
    where
        F: Future<Output = T> + Send + 'static,
        T: Send + 'static,
    {
        self.insert(handle.spawn(task))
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
        self.slots[index] = Some(
            match Pin::new(&mut task).poll(&mut Context::from_waker(&waker)) {
                Poll::Pending => Entry::Running(task),
                Poll::Ready(value) => {
                    waker.wake();
                    Entry::Finished(Box::new(value))
                }
            },
        );
        abort
    }

    fn take(&mut self, index: usize) -> Result<T, JoinError> {
        let item = self.slots[index].take().expect("duplicate completion");
        self.free.push(index);
        match item {
            Entry::Finished(value) => *value,
            Entry::Running(mut task) => {
                match Pin::new(&mut task).poll(&mut Context::from_waker(Waker::noop())) {
                    Poll::Ready(value) => value,
                    Poll::Pending => unreachable!("completion notification preceded its result"),
                }
            }
        }
    }

    /// Take one completed result if available.
    pub fn try_join_next(&mut self) -> Option<Result<T, JoinError>> {
        let index = lock(&self.completions).ready.pop_front()?;
        Some(self.take(index))
    }

    /// Poll for the next completion. An empty set returns `Ready(None)`.
    pub fn poll_join_next(&mut self, cx: &mut Context<'_>) -> Poll<Option<Result<T, JoinError>>> {
        if self.is_empty() {
            return Poll::Ready(None);
        }
        if let Some(result) = self.try_join_next() {
            return Poll::Ready(Some(result));
        }
        let waiter = cx.waker().clone();
        let mut completions = lock(&self.completions);
        if let Some(index) = completions.ready.pop_front() {
            drop(completions);
            isolate(|| drop(waiter));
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
