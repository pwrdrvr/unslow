//! On-demand diagnostics for Unslow tasks.
//!
//! A request schedules one ordinary poll per live async job. During that
//! poll a stack is captured at the first clone or wake of that poll's
//! context waker on the polling thread. Futures that do neither still
//! report their type and submission site. This samples one wait site and
//! cannot show every branch of a select or every task in a stock driver.
//! Stacks can contain application names and local source paths.

use super::Handle;
use crate::{lock, task};
use std::backtrace::Backtrace;
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::fmt;
use std::num::NonZeroU64;
use std::panic::Location;
use std::sync::{Arc, Mutex, Weak};
use tokio::sync::watch;

/// A snapshot of ordinary jobs that responded to a dump request.
#[derive(Debug)]
pub struct Dump {
    tasks: Tasks,
    idle: Vec<IdleWorker>,
}

/// A reply from a worker whose lane was idle when sampled. This identifies
/// actual threads that can respond to a request independently of user work.
#[derive(Clone, Debug)]
pub struct IdleWorker {
    owner: usize,
    driver: usize,
    thread: std::thread::ThreadId,
    delay: std::time::Duration,
}

impl IdleWorker {
    /// Logical owner queue.
    pub fn owner(&self) -> usize {
        self.owner
    }
    /// Physical worker that acknowledged the request.
    pub fn driver(&self) -> usize {
        self.driver
    }
    /// OS thread as identified by the standard library.
    pub fn thread_id(&self) -> std::thread::ThreadId {
        self.thread
    }
    /// Elapsed time from first request until this worker responded.
    /// Overlapping requesters can share the same sample.
    pub fn delay(&self) -> std::time::Duration {
        self.delay
    }
}

pub(crate) type Reply = watch::Receiver<Option<IdleWorker>>;

pub(crate) struct Checkpoint {
    since: std::time::Instant,
    reply: watch::Sender<Option<IdleWorker>>,
}

impl Checkpoint {
    pub(crate) fn start() -> Self {
        Self {
            since: std::time::Instant::now(),
            reply: watch::Sender::new(None),
        }
    }
    pub(crate) fn listen(&self) -> Reply {
        self.reply.subscribe()
    }

    // No queue lock here. The dump can have an arbitrary caller waker.
    pub(crate) fn respond(self, owner: usize, driver: usize) {
        let sample = IdleWorker {
            owner,
            driver,
            thread: std::thread::current().id(),
            delay: self.since.elapsed(),
        };
        task::isolate(move || {
            let _ = self.reply.send(Some(sample));
        });
    }
}

impl Dump {
    /// Jobs sorted by opaque Unslow task ID.
    pub fn tasks(&self) -> &Tasks {
        &self.tasks
    }

    /// Workers that acknowledged an idle lane probe. Each idle pool lane
    /// gets a single targeted notification. Reserves remain parked.
    pub fn idle_workers(&self) -> &[IdleWorker] {
        &self.idle
    }
}

/// Collection of job traces from a single request.
#[derive(Debug)]
pub struct Tasks(Vec<Task>);

impl Tasks {
    /// Visit tasks that ran a diagnostic poll.
    pub fn iter(&self) -> impl ExactSizeIterator<Item = &Task> {
        self.0.iter()
    }
}

/// The identity and sampled stack of an async job.
#[derive(Debug)]
pub struct Task {
    id: task::Id,
    trace: Arc<Trace>,
}

impl Task {
    /// The same identifier returned by the join handle.
    pub fn id(&self) -> task::Id {
        self.id
    }

    /// Where this job registered or used its waker during the sampled poll.
    pub fn trace(&self) -> &Trace {
        &self.trace
    }
}

/// A first observed waker stack, with the spawn site for context.
#[derive(Debug)]
pub struct Trace {
    future: &'static str,
    site: &'static Location<'static>,
    stack: Option<Backtrace>,
}

impl Trace {
    /// The caller of the spawning API.
    pub fn spawned_at(&self) -> &'static Location<'static> {
        self.site
    }

    /// A native stack captured on the polling worker, when available.
    pub fn backtrace(&self) -> Option<&Backtrace> {
        self.stack.as_ref()
    }
}

impl fmt::Display for Trace {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "{} spawned at {}", self.future, self.site)?;
        match &self.stack {
            Some(trace) => write!(f, "{trace}"),
            None => f.write_str("No context waker use observed in this poll."),
        }
    }
}

impl Handle {
    /// Ask all live Unslow jobs for a trace. The worker that owns each poll
    /// collects its trace. A request can cause a pending future to run again.
    ///
    /// The snapshot omits completed jobs, declared blocking sections, local
    /// tasks and work delegated to Tokio. Use a timeout if a poll may block
    /// without announcing it or a thread-park callback may block. Cancelling
    /// the request does not cancel jobs. An explicit dump also checks each
    /// idle owner for responsiveness and includes the driver replies.
    pub async fn dump(&self) -> Dump {
        let checkpoints = self.core.idle_checkpoints();
        let mut requests = Vec::new();
        for job in self.core.snapshot_jobs() {
            let id = task::Id::owner(job.id());
            if let Some(response) = job.request_trace() {
                requests.push((id, response));
            }
        }
        let mut tasks = Vec::new();
        for (id, mut response) in requests {
            if response.changed().await.is_ok()
                && let Some(trace) = response.borrow().clone()
            {
                tasks.push(Task { id, trace });
            }
        }
        tasks.sort_unstable_by_key(Task::id);
        let mut idle = Vec::new();
        for mut reply in checkpoints {
            if reply.changed().await.is_ok()
                && let Some(sample) = reply.borrow().clone()
            {
                idle.push(sample);
            }
        }
        Dump {
            tasks: Tasks(tasks),
            idle,
        }
    }

    /// Whether this task's current poll was asked to produce a trace.
    pub fn is_tracing() -> bool {
        ACTIVE
            .try_with(|slot| slot.borrow().as_ref().is_some_and(|poll| poll.tracing))
            .unwrap_or(false)
    }
}

// The catalog never owns a task. Do not call any task method while holding
// its mutex. In particular a wake can reenter submission and user code.
#[derive(Default)]
pub(crate) struct Catalog(Mutex<BTreeMap<NonZeroU64, Weak<dyn task::Runnable>>>);

impl Catalog {
    pub(crate) fn insert<T: task::Runnable + 'static>(&self, id: NonZeroU64, job: &Arc<T>) {
        lock(&self.0).insert(id, Arc::downgrade(job) as Weak<dyn task::Runnable>);
    }

    pub(crate) fn remove(&self, id: NonZeroU64) {
        lock(&self.0).remove(&id);
    }

    pub(crate) fn collect(&self, out: &mut Vec<task::Job>) {
        out.extend(lock(&self.0).values().filter_map(Weak::upgrade));
    }
}

type Channel = Option<Arc<Trace>>;
pub(crate) type Response = watch::Receiver<Channel>;

#[derive(Default)]
struct State {
    unavailable: bool,
    pending: Option<watch::Sender<Channel>>,
}

#[derive(Default)]
pub(crate) struct Slot(Mutex<State>);

impl Slot {
    pub(crate) fn request(&self) -> Option<Response> {
        let mut state = lock(&self.0);
        if state.unavailable {
            return None;
        }
        let tx = state
            .pending
            .get_or_insert_with(|| watch::Sender::new(None));
        Some(tx.subscribe())
    }

    // Serialize closing the channel with admission, even when a request
    // races job completion. Never invoke foreign wakers under this lock.
    fn end(&self, result: Channel, unavailable: bool) {
        let tx = {
            let mut state = lock(&self.0);
            state.unavailable = unavailable;
            state.pending.take()
        };
        if let Some(tx) = tx {
            task::isolate(move || {
                if result.is_some() {
                    let _ = tx.send(result);
                }
                drop(tx);
            });
        }
    }

    pub(crate) fn close(&self) {
        self.end(None, true);
    }
}

thread_local! {
    static ACTIVE: RefCell<Option<Reading>> = const { RefCell::new(None) };
}

struct Reading {
    slot: Arc<Slot>,
    key: *const (),
    tracing: bool,
    stack: Option<Backtrace>,
}

// Like task identity, this is scoped to a single synchronous poll. Only
// the original borrowed waker has this stack-slot key. No dereference.
pub(crate) struct Scope {
    previous: Option<Reading>,
    site: &'static Location<'static>,
    future: &'static str,
}

impl Scope {
    pub(crate) fn begin<T>(
        slot: &Arc<Slot>,
        key: *const (),
        site: &'static Location<'static>,
    ) -> Option<Self> {
        let tracing = lock(&slot.0)
            .pending
            .as_ref()
            .is_some_and(|tx| tx.receiver_count() != 0);
        let reading = Reading {
            slot: slot.clone(),
            key,
            tracing,
            stack: None,
        };
        // A caller-driven runtime can be polled during thread teardown.
        // Unavailable diagnostics must not unwind a claimed task.
        let Ok(previous) = ACTIVE.try_with(|active| active.replace(Some(reading))) else {
            slot.end(None, false);
            return None;
        };
        Some(Self {
            previous,
            site,
            future: std::any::type_name::<T>(),
        })
    }
}

impl Drop for Scope {
    fn drop(&mut self) {
        let reading = ACTIVE
            .replace(self.previous.take())
            .expect("active diagnostic scope");
        if reading.tracing {
            let trace = Trace {
                future: self.future,
                site: self.site,
                stack: reading.stack,
            };
            reading.slot.end(Some(Arc::new(trace)), false);
        }
    }
}

pub(crate) fn capture(key: *const ()) {
    let _ = ACTIVE.try_with(|slot| {
        let Ok(mut active) = slot.try_borrow_mut() else {
            return;
        };
        if let Some(r) = active.as_mut()
            && r.key == key
            && r.tracing
            && r.stack.is_none()
        {
            r.stack = Some(Backtrace::force_capture());
        }
    });
}

pub(crate) struct Blocking {
    slot: Arc<Slot>,
}

pub(crate) fn blocking() -> Option<Blocking> {
    let job = ACTIVE
        .try_with(|slot| slot.borrow().as_ref().map(|r| r.slot.clone()))
        .ok()??;
    {
        let mut state = lock(&job.0);
        if state.unavailable {
            return None;
        }
        state.unavailable = true;
    }
    job.close();
    Some(Blocking { slot: job })
}

impl Drop for Blocking {
    fn drop(&mut self) {
        lock(&self.slot.0).unavailable = false;
    }
}
