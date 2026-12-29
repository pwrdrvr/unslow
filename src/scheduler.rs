mod blocking;
mod burst;
pub(crate) mod current_thread;
mod external;
#[cfg(feature = "rt")]
mod io_batch;
mod metrics;
mod rejoin;
#[cfg(feature = "rt")]
pub(crate) use io_batch::IoGate;

use crate::lock;
use crate::runtime::{Config, Metrics};
use crate::task::{self, Job, JoinHandle};
use std::collections::VecDeque;
use std::future::Future;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::*};
use std::sync::{Arc, Condvar, Mutex, Weak};
use std::time::{Duration, Instant};

pub(crate) struct Core {
    pub(crate) id: crate::runtime::Id,
    pub config: Config,
    #[cfg(all(feature = "rt", tokio_unstable))]
    pub(crate) recorder: Option<Arc<crate::runtime::inspection::Recorder>>,
    lanes: Vec<Arc<Lane>>,
    next: AtomicUsize,
    stopping: AtomicBool,
    watch: Arc<Watch>,
    #[cfg(feature = "rt")]
    pub driver: Option<tokio::runtime::Handle>,
    #[cfg(feature = "rt")]
    pub(crate) caller_clock: std::sync::OnceLock<()>,
    #[cfg(feature = "rt")]
    blocking: Mutex<Option<tokio::runtime::Runtime>>,
}

// Prevent adjacent owners sharing a cache line with another Arc's header.
#[repr(align(128))]
pub(crate) struct Lane {
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    pub(crate) catalog: crate::runtime::dump::Catalog,
    pub id: usize,
    stride: usize,
    inbox_interval: u32,
    core: Weak<Core>,
    watch: Arc<Watch>,
    queue: Mutex<Queue>,
    inbox: Mutex<Inbox>,
    pending: AtomicBool,
    // Independent publishers, each serialized by a lock it already holds.
    // Transferring or draining a job never republishes an admission.
    injected: AtomicU64,
    local: AtomicU64,
    completed: AtomicU64,
    signals: Vec<Condvar>,
    helper_ready: Condvar,
}

// External submitters only append. The owner swaps in an empty buffer,
// releases the inbox lock, and drains the old one on its own. A producer
// never holds the inbox lock while acquiring the queue lock.
struct Inbox {
    jobs: Vec<Job>,
    sleeping: bool,
}

// Slab entries retain even a detached future which returned Pending without
// saving a Waker. Each task stays in its original slab across all transfers.
enum Entry {
    Live(Job),
    Free(usize),
}

#[derive(Default)]
struct Registry {
    slots: Vec<Entry>,
    free: Option<usize>,
}

impl Registry {
    fn next(&self) -> usize {
        self.free.unwrap_or(self.slots.len())
    }

    fn insert(&mut self, task: Job) {
        if let Some(index) = self.free {
            let Entry::Free(next) = self.slots[index] else {
                unreachable!()
            };
            self.free = (next != usize::MAX).then_some(next);
            self.slots[index] = Entry::Live(task);
        } else {
            self.slots.push(Entry::Live(task));
        }
    }

    fn remove(&mut self, index: usize) {
        debug_assert!(matches!(self.slots[index], Entry::Live(_)));
        self.slots[index] = Entry::Free(self.free.unwrap_or(usize::MAX));
        self.free = Some(index);
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Reason {
    Overload,
    Delay,
    Peer,
    Stall,
}

struct Ready {
    task: Job,
    epoch: u64,
    placed: u32,
    moved: Option<Reason>,
    isolated_root: bool,
}

#[derive(Default)]
struct Wide {
    poll: u64,
    peak: usize,
    sent: usize,
    chunk: usize,
}

impl Wide {
    fn observe(&mut self, poll: u64, depth: usize, owners: usize) -> usize {
        if self.poll != poll {
            // Use the last wide burst as a hint, never as evidence of
            // pressure. A misprediction only delays the next offer.
            self.chunk = (self.peak / owners / 32).clamp(2, 8) * 32;
            self.sent = 0;
            self.poll = poll;
        }
        self.peak = depth + self.sent;
        self.chunk
    }
}

const HOT_LIMIT: u8 = 3;

#[derive(Default)]
struct Queue {
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    checkpoint: Option<crate::runtime::dump::Checkpoint>,
    live: Registry,
    batch: Vec<Job>,
    fifo: VecDeque<Ready>,
    hot: Option<Ready>,
    fifo_only: bool,
    streak: u8,
    // Only the designated driver may dequeue. A superseded driver can finish
    // its current poll, then it parks without consuming another item.
    driver: usize,
    // The driver changes this flag on every turn. Keep it on this owner's
    // cache lines, away from other small allocations shared across lanes.
    driver_polling: bool,
    // Only current-thread runtimes can have multiple block_on callers
    // waiting on the same condition variable.
    caller_driving: bool,
    // Set under this lock before a native caller sleeps. Only a broadcast
    // under the same lock can clear it. A spurious wake may leave it set.
    caller_waiting: bool,
    caller_submissions: u64,
    // Only the caller-owned reactor parks a Tokio adapter here.
    #[cfg(feature = "rt")]
    clock_waiter: Option<std::task::Waker>,
    superseded: Vec<bool>,
    active: bool,
    // The coordinator observed a stationary poll with no one waiting.
    // The next publication to this active queue must also wake it.
    watch_armed: bool,
    closed: bool,
    epoch: u64,
    epoch_start: Option<Instant>,
    last_move: Option<Instant>,
    received: bool,
    burst: burst::Burst,
    wide: Wide,
    #[cfg(feature = "rt")]
    io: Option<Box<io_batch::Batch>>,
    stats: Metrics,
    workers: Box<[metrics::Worker]>,
    remote_wakes: u64,
    helpers: Option<Box<blocking::Helpers>>,
}

impl Queue {
    fn record_move(&mut self, reason: Option<Reason>) {
        match reason.unwrap_or(Reason::Stall) {
            Reason::Peer => {
                self.stats.delay_moves += 1;
                self.stats.peer_moves += 1;
            }
            Reason::Overload => self.stats.overload_moves += 1,
            Reason::Delay => self.stats.delay_moves += 1,
            Reason::Stall => self.stats.stall_moves += 1,
        }
    }

    fn reserve(&self) -> Option<usize> {
        self.superseded
            .iter()
            .enumerate()
            .position(|(i, &busy)| i != self.driver && !busy)
    }

    fn handoff(&mut self, slot: usize) {
        debug_assert!(self.driver_polling);
        debug_assert!(slot != self.driver && !self.superseded[slot]);
        self.burst.invalidate();
        self.superseded[self.driver] = true;
        self.driver = slot;
        self.driver_polling = false;
        self.stats.handoffs += 1;
    }

    fn depth(&self) -> usize {
        self.fifo.len() + usize::from(self.hot.is_some())
    }

    fn push(&mut self, mut ready: Ready, hot: bool) {
        ready.epoch = self.epoch;
        if hot && !self.fifo_only {
            if let Some(old) = self.hot.replace(ready) {
                self.fifo.push_back(old);
            }
        } else {
            self.fifo.push_back(ready);
        }
        self.stats.max_queue = self.stats.max_queue.max(self.depth());
    }

    fn requeue(&mut self, task: Job, placed: usize) {
        // At the handoff limit the next turn belongs to the FIFO. If
        // it was empty, don't let a fresh self-wake take that turn ahead
        // of the only other runnable task. Preserve older FIFO work.
        if self.streak >= HOT_LIMIT
            && self.fifo.is_empty()
            && let Some(peer) = self.hot.take()
        {
            self.fifo.push_back(peer);
        }
        self.workers[self.driver].scheduled += 1;
        self.push(
            Ready {
                task,
                epoch: 0,
                placed: placed as u32,
                moved: None,
                isolated_root: false,
            },
            false,
        );
    }

    fn pop(&mut self) -> Option<Ready> {
        // Short direct hand-offs keep a child and its waiting parent hot.
        // Force a FIFO turn after three hand-offs to bound starvation.
        if (self.streak < HOT_LIMIT || self.fifo.is_empty()) && self.hot.is_some() {
            self.streak = self.streak.saturating_add(1);
            self.hot.take()
        } else {
            self.streak = 0;
            self.burst.pop_front();
            self.fifo.pop_front()
        }
    }

    // Age only the entries known to have been present at two observations
    // a full delay apart. The coordinator advances this clock, never enqueue.
    fn sample(&mut self, now: Instant, delay: Duration) {
        if self
            .epoch_start
            .is_none_or(|t| now.saturating_duration_since(t) >= delay)
        {
            self.epoch = self.epoch.wrapping_add(1);
            self.epoch_start = Some(now);
        }
    }

    fn leased(&self, now: Instant, cooldown: Duration) -> bool {
        self.last_move
            .is_some_and(|t| now.saturating_duration_since(t) < cooldown)
    }

    // Allow a follow-up only for a confirmed stall, after the last
    // transfer has had time to drain. A producer still sending fresh
    // batches can spend a long time inside a single poll.
    fn cooling(&self, now: Instant, config: &Config, rescue: bool) -> bool {
        let interval = if rescue {
            config.cooldown.min(config.stall)
        } else {
            config.cooldown
        };
        self.leased(now, interval)
    }

    fn receiving(&self, now: Instant, config: &Config) -> bool {
        self.received && self.leased(now, config.cooldown)
    }

    fn pressure(&self, config: &Config) -> Option<Reason> {
        if self.depth() >= config.overload {
            Some(Reason::Overload)
        } else if self.depth() >= 2
            && self
                .fifo
                .front()
                .into_iter()
                .chain(&self.hot)
                .any(|item| self.epoch.wrapping_sub(item.epoch) >= 2)
        {
            Some(Reason::Delay)
        } else {
            None
        }
    }
}

// Indexed stack of idle owners. Only idle <-> active transitions edit it.
// A sender reads a hint, then rechecks idleness under the destination lock.
struct Idle {
    owners: Vec<usize>,
    position: Vec<usize>,
    armed: bool,
    recalled: bool,
}

impl Idle {
    fn all(&self) -> bool {
        self.owners.len() == self.position.len()
    }
}

// Sleep when the pool is idle or all observed long polls have empty queues.
// Workers have no timeout at all.
struct Watch {
    idle: Mutex<Idle>,
    available: AtomicUsize,
    signal: Condvar,
    checks: AtomicU64,
}

impl Watch {
    fn new(owners: usize) -> Self {
        Self {
            idle: Mutex::new(Idle {
                owners: (0..owners).collect(),
                position: (0..owners).collect(),
                armed: false,
                recalled: false,
            }),
            available: AtomicUsize::new(owners - 1),
            signal: Condvar::new(),
            checks: AtomicU64::new(0),
        }
    }
    fn activate(&self, id: usize) {
        let mut idle = lock(&self.idle);
        let i = idle.position[id];
        debug_assert_eq!(idle.owners[i], id);
        idle.owners.swap_remove(i);
        if let Some(&other) = idle.owners.get(i) {
            idle.position[other] = i;
        }
        self.available
            .store(idle.owners.last().copied().unwrap_or(usize::MAX), Relaxed);
        // Only interrupt an indefinite park. Repeated idle/active changes
        // within a sampling interval must not restart the timer or generate
        // a coordinator wake for every externally completed request.
        self.wake(&mut idle);
    }

    fn wake(&self, idle: &mut Idle) {
        if std::mem::take(&mut idle.armed) {
            self.signal.notify_one();
        }
    }

    // Only a lane with a previously measured stall can request an
    // immediate sample. Keep the ordinary idle-to-active timer unchanged.
    #[cold]
    fn recall(&self) {
        let mut idle = lock(&self.idle);
        if idle.armed {
            idle.recalled = true;
            self.wake(&mut idle);
        }
    }

    fn idle(&self, id: usize) {
        let mut idle = lock(&self.idle);
        idle.position[id] = idle.owners.len();
        idle.owners.push(id);
        self.available.store(id, Relaxed);
    }
}

impl Lane {
    #[cfg(all(feature = "rt", tokio_unstable))]
    pub(crate) fn task_panicked(&self) {
        if let Some(core) = self.core.upgrade()
            && core.config.threads.shutdown_on_panic
        {
            core.close();
        }
    }

    #[cfg(test)]
    fn inject<F>(
        self: &Arc<Self>,
        future: F,
        stopping: &AtomicBool,
    ) -> Result<JoinHandle<F::Output>, F>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        self.inject_ready(
            task::Submission::new(
                future,
                #[cfg(all(feature = "rt", tokio_unstable))]
                None,
            ),
            stopping,
        )
    }

    fn inject_ready<F>(
        self: &Arc<Self>,
        submission: task::Submission<F>,
        stopping: &AtomicBool,
    ) -> Result<JoinHandle<F::Output>, F>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        let mut inbox = lock(&self.inbox);
        if stopping.load(Acquire) {
            drop(inbox);
            return Err(submission.future);
        }
        let (task, join) = task::create(self, submission);
        if inbox.jobs.is_empty() {
            self.pending.store(true, Release);
        }
        inbox.jobs.push(task);
        // Only the inbox lock holder may advance this counter.
        let injected = self.injected.load(Relaxed);
        self.injected.store(injected + 1, Release);
        let wake = std::mem::take(&mut inbox.sleeping);
        drop(inbox);
        if wake {
            let mut q = lock(&self.queue);
            if !q.closed && self.pending.load(Acquire) {
                self.start(&mut q);
                #[cfg(feature = "rt")]
                if let Some(waiter) = q.clock_waiter.take() {
                    drop(q);
                    waiter.wake();
                }
            }
        }
        Ok(join)
    }

    #[inline]
    fn inbox_due(&self, q: &Queue) -> bool {
        // Keep integer division out of the ordinary power-of-two path.
        let interval = self.inbox_interval;
        let due = if interval == 16 {
            q.stats.polls & 15 == 0
        } else {
            q.stats.polls.is_multiple_of(u64::from(interval))
        };
        (q.streak >= HOT_LIMIT || due) && self.pending.load(Acquire)
    }

    fn receive(&self, q: &mut Queue, parking: bool) {
        let mut inbox = lock(&self.inbox);
        if inbox.jobs.is_empty() {
            if parking {
                // Arm the sleep while holding the same lock as the producer.
                // Its subsequent start() takes the queue lock before signaling.
                inbox.sleeping = true;
            }
            return;
        }
        let mut batch = std::mem::take(&mut q.batch);
        std::mem::swap(&mut inbox.jobs, &mut batch);
        self.pending.store(false, Release);
        drop(inbox);
        // The coordinator can drain an inbox before the driver wakes up.
        // A hot wake can overtake the root before its first poll.
        let isolated_root = q.received && batch.len() == 1 && q.depth() == 0;
        let placed = (self.id + self.stride * q.driver) as u32;
        q.stats.spawns += batch.len() as u64;
        for task in batch.drain(..) {
            q.push(
                Ready {
                    task,
                    epoch: 0,
                    placed,
                    moved: None,
                    isolated_root,
                },
                false,
            );
        }
        q.batch = batch;
        // A starting worker can take a batch before the producer gets the
        // queue lock for its notification. It must also arm observation.
        if !q.closed {
            self.start(q);
        }
    }

    fn start(&self, q: &mut Queue) {
        if q.needs_helper() {
            self.helper_ready.notify_one();
        }
        if q.watch_armed {
            debug_assert!(q.active);
            q.watch_armed = false;
            self.watch.recall();
        }
        if !q.active {
            q.active = true;
            if self.monitored() {
                self.watch.activate(self.id);
            }
            q.stats.activations += 1;
            // In caller-owned reactor mode only the stock adapter can
            // run this queue. The submission or wake path takes its waker
            // and signals it after unlocking. Nobody waits on signals[0].
            #[cfg(feature = "rt")]
            if q.clock_waiter.is_some() {
                return;
            }
            if q.caller_driving {
                self.signal_callers(q);
            } else {
                self.signals[q.driver].notify_one();
            }
        }
    }

    fn monitored(&self) -> bool {
        // A single physical worker has neither a peer nor a coordinator.
        self.stride > 1 || self.signals.len() > 1
    }

    fn push(&self, task: Job, wake: bool) {
        let mut q = lock(&self.queue);
        if q.closed {
            // Only an idle -> notified transition gets here. Idle tasks
            // always have a home registry entry. Shutdown owns that entry
            // and will close it in its sweep. Closing here would recurse
            // through an arbitrarily deep chain of join waiters.
            return;
        }
        if !q.active && q.workers[q.driver].exchange.is_some() {
            q.response(wake, task.id());
        }
        let placed = self.id + self.stride * q.driver;
        if crate::context::on_worker(self.core.as_ptr()) {
            let driver = q.driver;
            q.workers[driver].scheduled += 1;
        } else {
            q.remote_wakes += 1;
        }
        q.push(
            Ready {
                task,
                epoch: 0,
                placed: placed as u32,
                moved: None,
                isolated_root: false,
            },
            true,
        );
        #[cfg(feature = "rt")]
        if let Some(batch) = &q.io {
            batch.ready(q.depth());
        }
        self.start(&mut q);
        #[cfg(feature = "rt")]
        if let Some(waiter) = q.clock_waiter.take() {
            drop(q);
            waiter.wake();
        }
    }

    // The successful idle-to-notified transition owns one queue entry.
    // A failed relocation must forward exactly that entry to its prior
    // owner. The task's registry never changes lanes.
    pub fn enqueue(&self, owner: usize, task: Job, wake: bool) {
        if owner == self.id {
            self.push(task, wake);
        } else if let Some(core) = self.core.upgrade() {
            let fallback = if wake && core.config.peer_recovery {
                self.rejoin(&core, owner, task)
            } else {
                Err(task)
            };
            if let Err(task) = fallback {
                core.lanes[owner].push(task, wake);
            }
        }
    }

    pub fn retain(&self, task: Job) -> Option<usize> {
        let mut q = lock(&self.queue);
        if q.closed {
            return None;
        }
        let index = q.live.next();
        q.live.insert(task);
        Some(index)
    }

    pub fn retire(&self, key: usize) {
        // A task can retire on another lane. Publish its admission to
        // readers of this RMW sequence, always on the original home.
        self.completed.fetch_add(1, Release);
        if key == usize::MAX {
            return;
        }
        let mut q = lock(&self.queue);
        if !q.closed {
            q.live.remove(key);
        }
    }

    fn next(&self, worker: usize, core: &Core, yielded: Option<Job>) -> Option<Job> {
        let stopping = &core.stopping;
        let slot = worker / self.stride;
        let mut q = lock(&self.queue);
        if q.driver == slot {
            if q.burst.check_turn == q.stats.polls
                && q.driver_polling
                && !q.closed
                && !stopping.load(Acquire)
            {
                core.after_poll(&mut q, self.id);
            }
            q.driver_polling = false;
        } else {
            q.superseded[slot] = false;
        }
        if let Some(task) = yielded {
            // Fold a wake during poll into the lock used for the next
            // dequeue. Even a superseded worker must publish to the current
            // driver. The worker owns the reference until insertion or close.
            if q.closed || stopping.load(Acquire) {
                drop(q);
                task.close();
                return None;
            }
            let placed = self.id + self.stride * q.driver;
            q.requeue(task, placed);
            self.start(&mut q);
        }
        let mut before_wait = true;
        loop {
            if q.closed || stopping.load(Acquire) {
                return None;
            }
            if q.driver == slot {
                #[cfg(all(tokio_unstable, feature = "taskdump"))]
                if let Some(request) = q.checkpoint.take() {
                    drop(q);
                    // A request can arrive while the park callback is
                    // running. Complete that transition before replying,
                    // even if the worker had no need to sleep in the OS.
                    if !before_wait && let Some(wake) = &core.config.threads.unpark {
                        crate::runtime::Threads::invoke(wake);
                    }
                    before_wait = true;
                    request.respond(self.id, worker);
                    q = lock(&self.queue);
                    continue;
                }
                if q.depth() == 0 {
                    self.receive(&mut q, true);
                    if let Some(invitation) = q.burst.invitation.take()
                        && q.depth() == 0
                    {
                        drop(q);
                        core.take_offered(self, invitation);
                        q = lock(&self.queue);
                        continue;
                    }
                } else if self.inbox_due(&q) {
                    self.receive(&mut q, false);
                }
                if let Some(ready) = q.pop() {
                    q.driver_polling = true;
                    q.stats.polls += 1;
                    q.workers[slot].dispatch();
                    if ready.placed as usize != worker {
                        q.record_move(ready.moved);
                    } else if ready.isolated_root && ready.moved.is_none() && q.depth() == 0 {
                        q.burst.external_turn = Some(q.stats.polls);
                    }
                    return Some(ready.task);
                }
                if q.active {
                    q.burst.invalidate();
                    q.watch_armed = false;
                    q.active = false;
                    #[cfg(feature = "rt")]
                    q.signal_driver();
                    if self.monitored() {
                        self.watch.idle(self.id);
                    }
                }
            }
            if before_wait && let Some(park) = &core.config.threads.park {
                // Callbacks can submit, wake existing work or close a queue.
                // Recheck the entire predicate after reacquiring the lock.
                drop(q);
                crate::runtime::Threads::invoke(park);
                q = lock(&self.queue);
                before_wait = false;
                continue;
            }
            q.stats.parks += 1;
            q.workers[slot].park();
            q = self.signals[slot]
                .wait(q)
                .unwrap_or_else(|e| e.into_inner());
            q.workers[slot].wake();
            before_wait = true;
            if let Some(wake) = &core.config.threads.unpark {
                drop(q);
                crate::runtime::Threads::invoke(wake);
                q = lock(&self.queue);
            }
        }
    }
}

impl Core {
    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    pub(crate) fn idle_checkpoints(&self) -> Vec<crate::runtime::dump::Reply> {
        if self.config.workers == 0 {
            return Vec::new();
        }
        let mut replies = Vec::new();
        for lane in &self.lanes {
            let mut q = lock(&lane.queue);
            if q.active || q.closed || q.driver_polling || self.stopping.load(Acquire) {
                continue;
            }
            if q.checkpoint.is_none() {
                q.checkpoint = Some(crate::runtime::dump::Checkpoint::start());
                lane.signals[q.driver].notify_one();
            }
            replies.push(q.checkpoint.as_ref().unwrap().listen());
        }
        replies
    }

    #[cfg(all(tokio_unstable, feature = "taskdump"))]
    pub(crate) fn snapshot_jobs(&self) -> Vec<Job> {
        let mut jobs = Vec::new();
        for lane in &self.lanes {
            lane.catalog.collect(&mut jobs);
        }
        jobs
    }

    pub fn new(
        config: Config,
        #[cfg(feature = "rt")] driver: Option<tokio::runtime::Handle>,
    ) -> Arc<Self> {
        let watch = Arc::new(Watch::new(config.owners));
        Arc::new_cyclic(|core| {
            let lanes = (0..config.owners)
                .map(|id| {
                    // Caller-driven lanes also need a signal for slot zero.
                    let width = (config.workers - id).div_ceil(config.owners).max(1);
                    Arc::new(Lane {
                        #[cfg(all(tokio_unstable, feature = "taskdump"))]
                        catalog: Default::default(),
                        id,
                        stride: config.owners,
                        inbox_interval: config.inbox_interval,
                        core: core.clone(),
                        watch: watch.clone(),
                        injected: AtomicU64::new(0),
                        local: AtomicU64::new(0),
                        completed: AtomicU64::new(0),
                        inbox: Mutex::new(Inbox {
                            jobs: Vec::new(),
                            sleeping: true,
                        }),
                        pending: AtomicBool::new(false),
                        queue: Mutex::new(Queue {
                            superseded: vec![false; width],
                            workers: (0..width).map(|_| metrics::Worker::default()).collect(),
                            ..Default::default()
                        }),
                        signals: (0..width).map(|_| Condvar::new()).collect(),
                        helper_ready: Condvar::new(),
                    })
                })
                .collect();
            Core {
                id: crate::runtime::Id::next(),
                #[cfg(all(feature = "rt", tokio_unstable))]
                recorder: config
                    .threads
                    .inspection
                    .bind(driver.as_ref(), config.workers),
                config,
                lanes,
                watch,
                next: AtomicUsize::new(0),
                stopping: AtomicBool::new(false),
                #[cfg(feature = "rt")]
                driver,
                #[cfg(feature = "rt")]
                caller_clock: std::sync::OnceLock::new(),
                #[cfg(feature = "rt")]
                blocking: Mutex::new(None),
            }
        })
    }

    // Without an I/O driver, only explicit blocking submissions require a
    // Tokio pool. Serialize first use with shutdown and never start a thread
    // or drop a user's closure while holding this lock.
    #[cfg(feature = "rt")]
    pub(crate) fn blocking_pool(&self) -> Option<tokio::runtime::Handle> {
        let mut pool = lock(&self.blocking);
        if self.stopping.load(Acquire) {
            return None;
        }
        let rt = pool.get_or_insert_with(|| {
            let mut builder = tokio::runtime::Builder::new_current_thread();
            self.config.threads.blocking(&mut builder);
            if let Some(n) = self.config.max_blocking {
                builder.max_blocking_threads(n);
            }
            builder.build().expect("unable to create the blocking pool")
        });
        Some(rt.handle().clone())
    }

    #[cfg(all(feature = "rt", tokio_unstable))]
    pub(crate) fn stock_metrics(&self) -> Option<tokio::runtime::RuntimeMetrics> {
        if let Some(d) = &self.driver {
            return Some(d.metrics());
        }
        lock(&self.blocking).as_ref().map(|rt| rt.metrics())
    }

    #[cfg_attr(all(feature = "rt", tokio_unstable), track_caller)]
    pub fn submit<F>(&self, worker: Option<usize>, future: F) -> Result<JoinHandle<F::Output>, F>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        #[cfg(all(feature = "rt", tokio_unstable))]
        if self.recorder.is_some() && self.stopping.load(Acquire) {
            return Err(future);
        }
        let submission = task::Submission::new(
            future,
            #[cfg(all(feature = "rt", tokio_unstable))]
            self.recorder.as_ref(),
        );
        let caller =
            worker.is_none() && self.config.workers == 0 && crate::context::active_caller(self);
        let Some(worker) = worker.or_else(|| caller.then_some(0)) else {
            let id = crate::context::root_owner(self, || {
                self.next.fetch_add(1, Relaxed) % self.lanes.len()
            });
            return self.lanes[id].inject_ready(submission, &self.stopping);
        };
        let id = if worker < self.lanes.len() {
            worker
        } else {
            worker % self.lanes.len()
        };
        let lane = &self.lanes[id];
        let mut q = lock(&lane.queue);
        if q.closed || self.stopping.load(Acquire) {
            drop(q);
            return Err(submission.future);
        }
        let (task, join) = task::create(lane, submission);
        let placed = id + lane.stride * q.driver;
        q.push(
            Ready {
                task,
                epoch: 0,
                placed: placed as u32,
                moved: None,
                isolated_root: false,
            },
            !caller,
        );
        q.stats.spawns += 1;
        if caller {
            q.caller_submissions += 1;
        } else {
            q.stats.nested_spawns += 1;
        }
        lane.local
            .store(q.stats.nested_spawns + q.caller_submissions, Release);
        let driver = q.driver;
        q.workers[driver].scheduled += 1;
        lane.start(&mut q);
        let depth = q.depth();
        if self.config.owners > 1
            && worker == placed
            && (depth == 1 || depth >= self.config.overload)
        {
            self.admission(&mut q, depth);
        }
        #[cfg(feature = "rt")]
        if caller && let Some(waiter) = q.clock_waiter.take() {
            drop(q);
            waiter.wake();
        }
        Ok(join)
    }

    #[cold]
    fn offer(&self, src: &mut Queue) {
        let depth = src.depth();
        let chunk = src.wide.observe(src.stats.polls, depth, self.lanes.len());
        if depth >= chunk + 64 && self.offer_chunk(src, chunk) {
            src.wide.sent += chunk;
        }
    }

    fn offer_chunk(&self, src: &mut Queue, chunk: usize) -> bool {
        let Some(target) = self.lanes.get(self.watch.available.load(Relaxed)) else {
            return false;
        };
        let Ok(mut dst) = target.queue.try_lock() else {
            return false;
        };
        if dst.closed || dst.active || target.pending.load(Acquire) {
            return false;
        }
        let now = Instant::now();
        // A sustained producer can export fresh work repeatedly. No owner
        // may reverse direction during its lease, even if it falls idle.
        if (src.received && src.leased(now, self.config.cooldown))
            || (!dst.received && dst.leased(now, self.config.cooldown))
        {
            return false;
        }
        Balancer::send(src, target, &mut dst, Reason::Overload, chunk, now);
        true
    }

    // Tokio resources (including a ready socket, semaphore or channel) rely
    // on a per-poll cooperative budget. Enter the handle once, keeping the
    // actual queue, task waker, poll and park entirely on this caller. The
    // outer waker signals only this thread's cached parker between turns.
    // It is never stored in a task or used as an idle wakeup mechanism.
    fn drive<T>(&self, mut turn: impl FnMut() -> std::task::Poll<T>) -> T {
        #[cfg(feature = "rt")]
        if let Some(driver) = &self.driver {
            return driver.block_on(std::future::poll_fn(|cx| {
                let poll = turn();
                if poll.is_pending() {
                    cx.waker().wake_by_ref();
                }
                poll
            }));
        }
        loop {
            if let std::task::Poll::Ready(output) = turn() {
                return output;
            }
        }
    }

    pub fn work(&self, worker: usize) {
        let lane = &self.lanes[worker % self.lanes.len()];
        let slot = worker / self.lanes.len();
        lock(&lane.queue).workers[slot].thread = Some(std::thread::current().id());
        let mut yielded = None;
        self.drive(|| {
            let Some(task) = lane.next(worker, self, yielded.take()) else {
                return std::task::Poll::Ready(());
            };
            yielded = task.run(lane.id);
            std::task::Poll::Pending
        });
        lock(&lane.queue).workers[slot].finish();
    }

    pub fn metrics(&self) -> Metrics {
        let mut m = Metrics {
            cpu_budget: self.config.cpu_budget,
            worker_threads: self.config.workers,
            owners: self.lanes.len(),
            coordinator_checks: self.watch.checks.load(Relaxed),
            ..Default::default()
        };
        for lane in &self.lanes {
            let q = lock(&lane.queue);
            let incoming = lock(&lane.inbox).jobs.len();
            let accepted = q.stats.spawns + incoming as u64;
            m.queued += q.depth() + incoming;
            m.live += accepted.saturating_sub(lane.completed.load(Relaxed)) as usize;
            m.in_poll +=
                usize::from(q.driver_polling) + q.superseded.iter().filter(|&&x| x).count();
            if let Some(helpers) = &q.helpers {
                m.in_poll += helpers.polling;
                m.replacement_threads += helpers.threads.len();
            }
            m.spawns += accepted;
            m.nested_spawns += q.stats.nested_spawns;
            m.polls += q.stats.polls;
            m.max_queue = m.max_queue.max(q.stats.max_queue);
            m.activations += q.stats.activations;
            m.parks += q.stats.parks;
            m.io_waits += q.stats.io_waits;
            m.batches += q.stats.batches;
            m.handoffs += q.stats.handoffs;
            m.overload_moves += q.stats.overload_moves;
            m.delay_moves += q.stats.delay_moves;
            m.stall_moves += q.stats.stall_moves;
            m.peer_moves += q.stats.peer_moves;
        }
        m
    }

    pub fn close(&self) {
        if self.stopping.swap(true, AcqRel) {
            return;
        }
        {
            // Pair with the wait predicate to avoid a shutdown lost wake.
            let _guard = lock(&self.watch.idle);
            self.watch.signal.notify_one();
        }
        #[cfg(feature = "rt")]
        let blocking = lock(&self.blocking).take();
        // First detach every queue. A destructor may wake tasks on another
        // lane, and must never run under a queue lock or before the cutoff.
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        let mut checkpoints = Vec::new();
        let mut detached = Vec::with_capacity(self.lanes.len());
        for lane in &self.lanes {
            let mut q = lock(&lane.queue);
            q.closed = true;
            #[cfg(all(tokio_unstable, feature = "taskdump"))]
            if let Some(request) = q.checkpoint.take() {
                checkpoints.push(request);
            }
            #[cfg(feature = "rt")]
            q.signal_driver();
            lane.receive(&mut q, false);
            let live = std::mem::take(&mut q.live);
            let fifo = std::mem::take(&mut q.fifo);
            let hot = q.hot.take();
            #[cfg(feature = "rt")]
            let waiter = q.clock_waiter.take();
            for signal in &lane.signals {
                signal.notify_one();
            }
            lane.helper_ready.notify_all();
            detached.push((live, fifo, hot));
            #[cfg(feature = "rt")]
            {
                drop(q);
                drop(waiter);
            }
        }
        #[cfg(feature = "rt")]
        if let Some(pool) = blocking {
            pool.shutdown_background();
        }
        #[cfg(all(tokio_unstable, feature = "taskdump"))]
        for request in checkpoints {
            task::isolate(|| drop(request));
        }
        for (live, fifo, hot) in detached {
            // A queued task may never have suspended and entered the slab.
            // close() claims the poll right at most once across both lists.
            for item in fifo.into_iter().chain(hot) {
                item.task.close();
            }
            for entry in live.slots {
                if let Entry::Live(task) = entry {
                    task.close();
                }
            }
        }
    }
}

// A single coordinator samples dequeue progress. There is no per-poll clock
// read for detecting a stall. A changed sequence resets the current poll
// timestamp while retaining recent slow-poll pace so a freshly rolled-over
// long poll does not look like a fast progressing rescue target.
#[derive(Clone, Copy)]
struct Observation {
    turn: u64,
    activations: u64,
    handoffs: u64,
    since: Instant,
    pace: Duration,
    recovery: Duration,
    polling: bool,
    proven: bool,
    stalled: bool,
}

impl Observation {
    fn new(now: Instant) -> Self {
        Self {
            turn: 0,
            activations: 0,
            handoffs: 0,
            since: now,
            pace: Duration::ZERO,
            recovery: Duration::ZERO,
            polling: false,
            proven: false,
            stalled: false,
        }
    }

    fn observe(
        &mut self,
        q: &Queue,
        now: Instant,
        threshold: Duration,
    ) -> (bool, bool, Option<Duration>) {
        if !q.active || self.activations != q.stats.activations {
            // Either currently idle or went idle and reactivated since our
            // last scan (e.g. while the coordinator was parked or contended).
            // Never attribute an idle gap to poll pace or skip confirmation.
            let advanced = self.turn != q.stats.polls;
            self.turn = q.stats.polls;
            self.activations = q.stats.activations;
            self.handoffs = q.stats.handoffs;
            self.since = now;
            self.pace = Duration::ZERO;
            self.recovery = Duration::ZERO;
            self.polling = q.active && q.driver_polling;
            self.proven = false;
            self.stalled = false;
            return (advanced, false, None);
        }
        if self.handoffs != q.stats.handoffs || !q.driver_polling {
            // A reserve handoff switched drivers between scans (or the driver
            // is not currently polling). Retain slow-poll pace for the lane
            // while holding confirmation and avoiding a bogus completion sample
            // from the still-blocked superseded driver.
            let advanced = self.turn != q.stats.polls;
            self.turn = q.stats.polls;
            self.handoffs = q.stats.handoffs;
            self.since = now;
            self.recovery = Duration::ZERO;
            self.polling = q.driver_polling;
            self.proven = false;
            self.stalled = false;
            return (advanced, false, None);
        }
        let delta = q.stats.polls.wrapping_sub(self.turn);
        if !self.polling {
            // Woke from idle or a reserve handoff. Wait for a subsequent scan
            // to confirm sustained progress so a brief short burst followed by
            // a long poll does not immediately qualify as a fast target.
            self.turn = q.stats.polls;
            self.since = now;
            self.recovery = Duration::ZERO;
            self.polling = true;
            self.proven = false;
            self.stalled = false;
            return (delta != 0, false, None);
        }
        let elapsed = now.saturating_duration_since(self.since);
        if delta != 0 {
            let mut finished_slow = None;
            if self.stalled {
                // Keep the full stalled duration even if brief short work ran
                // between two long polls before this scan.
                self.pace = elapsed.max(self.pace / 2);
                self.recovery = Duration::ZERO;
                finished_slow = Some(elapsed);
            } else {
                let avg = elapsed / delta.clamp(1, u64::from(u32::MAX)) as u32;
                if avg >= threshold {
                    self.pace = avg.max(self.pace / 2);
                    self.recovery = Duration::ZERO;
                    finished_slow = Some(avg);
                } else if self.pace >= threshold {
                    // Decay pace by elapsed non-stalled time rather than scan
                    // count so small check intervals cannot clear a long-poll
                    // pace during a brief short-task burst.
                    self.recovery = self.recovery.saturating_add(elapsed);
                    if self.recovery >= threshold {
                        self.recovery = Duration::ZERO;
                        let decayed = self.pace / 2;
                        self.pace = if decayed < threshold {
                            Duration::ZERO
                        } else {
                            decayed
                        };
                    }
                } else {
                    self.pace = Duration::ZERO;
                    self.recovery = Duration::ZERO;
                }
            }
            self.turn = q.stats.polls;
            self.since = now;
            self.proven = true;
            self.stalled = false;
            return (true, false, finished_slow);
        }
        let stalled = elapsed >= threshold;
        if stalled {
            self.stalled = true;
        }
        (false, stalled, None)
    }
}

struct Request {
    source: usize,
    turn: u64,
    reason: Reason,
}

struct Balancer {
    observed: Vec<Observation>,
    idle: Vec<usize>,
    // Rescue-only destinations. A turn denotes a spare on a stalled
    // lane. None denotes a former receiver that has already drained.
    fallback: Vec<(usize, Option<u64>)>,
    requests: Vec<Request>,
    // Exponentially smoothed duration of recently completed slow polls across
    // turning-over lanes so permanently stuck lanes cannot poison the slow
    // fallback threshold.
    pool_pace: Duration,
    // Rotating start lane for single-slot slow rescues so lower-indexed
    // blocked lanes cannot starve higher-indexed blocked lanes.
    slow_cursor: usize,
}

impl Balancer {
    fn new(owners: usize) -> Self {
        let now = Instant::now();
        Self {
            observed: vec![Observation::new(now); owners],
            idle: Vec::with_capacity(owners),
            fallback: Vec::with_capacity(owners),
            requests: Vec::with_capacity(owners),
            pool_pace: Duration::ZERO,
            slow_cursor: 0,
        }
    }

    fn check(&mut self, core: &Core, now: Instant) -> bool {
        let mut quiet = true;
        self.requests.clear();
        self.idle.clear();
        self.fallback.clear();
        let mut progressing = None;
        let mut slow: Option<(Duration, usize, usize)> = None;
        let config = &core.config;
        for lane in &core.lanes {
            let Ok(mut q) = lane.queue.try_lock() else {
                quiet = false;
                continue;
            };
            if q.active && lane.pending.load(Acquire) {
                lane.receive(&mut q, false);
            }
            let (advanced, stalled, finished_slow) =
                self.observed[lane.id].observe(&q, now, config.stall);
            if let Some(dur) = finished_slow {
                self.pool_pace = if self.pool_pace.is_zero() {
                    dur
                } else {
                    let capped = dur.min(self.pool_pace.saturating_mul(4));
                    (self.pool_pace / 8).saturating_mul(7) + capped / 8
                };
            }
            q.sample(now, config.delay);
            if q.closed {
                continue;
            }
            if !q.active {
                if !q.leased(now, config.cooldown) {
                    self.idle.push(lane.id);
                } else if q.received {
                    // A drained receiver can take another rescue. Never
                    // send the batch back to a recently idle donor.
                    self.fallback.push((lane.id, None));
                }
                continue;
            }
            // Short jobs can publish the next admission just as a poll
            // ends. Keep the ordinary timed checks through those gaps.
            quiet &= stalled
                && q.depth() == 0
                && now.saturating_duration_since(self.observed[lane.id].since)
                    >= config.stall.saturating_mul(8);
            let leased = q.leased(now, config.cooldown);
            if stalled {
                if q.depth() == 0 {
                    // An uneven pool may have its only reserve here.
                    // Keep it parked until another stalled lane needs it.
                    if (!leased || q.received) && q.reserve().is_some() {
                        self.fallback.push((lane.id, Some(q.stats.polls)));
                    }
                    continue;
                }
                if q.cooling(now, config, true) {
                    continue;
                }
                if let Some(slot) = q.reserve() {
                    // The queue stays on the same lane. Preserve its
                    // actual transfer history, just as in block_in_place.
                    q.handoff(slot);
                    lane.signals[slot].notify_one();
                } else if !q.receiving(now, config) {
                    self.requests.push(Request {
                        source: lane.id,
                        turn: q.stats.polls,
                        reason: Reason::Stall,
                    });
                }
            } else {
                // A busy receiver may be the only way out. During its lease
                // consider it only after observing a new turn, and require
                // proven poll completion rather than a fresh rollover into
                // another long poll.
                let obs = self.observed[lane.id];
                if obs.proven && (!leased || (q.received && advanced)) {
                    if obs.pace < config.stall {
                        if progressing.is_none_or(|(n, _)| q.depth() < n) {
                            progressing = Some((q.depth(), lane.id));
                        }
                    } else if advanced
                        && slow.is_none_or(|(p, n, _)| (obs.pace, q.depth()) < (p, n))
                    {
                        slow = Some((obs.pace, q.depth(), lane.id));
                    }
                }
                if leased {
                    continue;
                }
                let pressure = if q.burst.slow(now) {
                    Some(Reason::Overload)
                } else {
                    q.pressure(config)
                };
                if let Some(reason) = pressure {
                    self.requests.push(Request {
                        source: lane.id,
                        turn: q.stats.polls,
                        reason,
                    });
                }
            }
        }
        // Check all observations (including lock-contended lanes) so transient
        // contention cannot wipe `pool_pace` and bypass Winsorization.
        if !self.observed.iter().any(|o| o.pace >= config.stall) {
            self.pool_pace = Duration::ZERO;
        }
        // Stalled polls have priority. A busy-but-progressing lane may accept
        // a rescue if no idle owner remains. Ordinary balancing only uses idle owners.
        for stall in [true, false] {
            let mut first_unserved = None;
            for (idx, request) in self
                .requests
                .iter()
                .enumerate()
                .filter(|(_, r)| (r.reason == Reason::Stall) == stall)
            {
                let destination = self.idle.pop().map(|id| (id, None)).or_else(|| {
                    if !stall {
                        return None;
                    }
                    self.fallback
                        .pop()
                        .or_else(|| progressing.take().map(|(_, id)| (id, None)))
                });
                let Some((destination, reserve_turn)) = destination else {
                    if stall {
                        first_unserved = Some(idx);
                    }
                    break;
                };
                Self::transfer(core, request, destination, reserve_turn, now);
            }
            if stall
                && let Some(start) = first_unserved
                && let Some((pace, _, destination)) = slow
            {
                let owners = core.lanes.len();
                let limit = self.pool_pace.max(pace).saturating_mul(6);
                if let Some(request) = self.requests[start..]
                    .iter()
                    .filter(|r| {
                        r.reason == Reason::Stall
                            && now.saturating_duration_since(self.observed[r.source].since) >= limit
                    })
                    .min_by_key(|r| (r.source + owners - self.slow_cursor) % owners)
                {
                    self.slow_cursor = (request.source + 1) % owners;
                    Self::transfer(core, request, destination, None, now);
                }
            }
        }
        quiet
    }

    // A running poll cannot benefit from another sample until it has work
    // behind it. Under the coordinator wait mutex, recheck the observation
    // and arm both publication paths on each active lane. Never block for a
    // lane here: queue -> idle is the normal blocking order. A partial arm
    // is harmless. The next publication simply finds no sleeping watcher.
    #[cold]
    fn arm_empty_polls(&self, core: &Core, _idle: &Idle) -> bool {
        for lane in &core.lanes {
            let Ok(mut q) = lane.queue.try_lock() else {
                return false;
            };
            if !q.active {
                continue; // activate() always wakes an armed coordinator
            }
            if q.closed
                || q.depth() != 0
                || !q.driver_polling
                || q.stats.polls != self.observed[lane.id].turn
                || q.burst.invitation.is_some()
            {
                return false;
            }
            let Ok(mut inbox) = lane.inbox.try_lock() else {
                return false;
            };
            if !inbox.jobs.is_empty() {
                return false;
            }
            // An injector consuming sleeping calls start() after dropping
            // this mutex. If a driver drains it first, receive() does so.
            inbox.sleeping = true;
            q.watch_armed = true;
        }
        true
    }

    fn transfer(
        core: &Core,
        request: &Request,
        destination: usize,
        reserve_turn: Option<u64>,
        now: Instant,
    ) {
        let config = &core.config;
        let target = &core.lanes[destination];
        let Ok(mut src) = core.lanes[request.source].queue.try_lock() else {
            return;
        };
        if request.reason != Reason::Stall
            && !src.closed
            && !src.leased(now, config.cooldown)
            && src.burst.slow(now)
        {
            core.share(&mut src, request.source, now);
            return;
        }
        let Ok(mut dst) = target.queue.try_lock() else {
            return;
        };
        if src.closed
            || dst.closed
            || src.depth() == 0
            || src.cooling(now, config, request.reason == Reason::Stall)
            || src.receiving(now, config)
            || (dst.leased(now, config.cooldown)
                && (request.reason != Reason::Stall || !dst.received))
        {
            return;
        }
        let (reason, count) = if request.reason == Reason::Stall {
            if src.stats.polls != request.turn || !src.driver_polling {
                return;
            }
            (Reason::Stall, src.depth())
        } else {
            if dst.active {
                return;
            }
            let Some(reason) = src.pressure(config) else {
                return;
            };
            (reason, src.depth() / 2)
        };
        if let Some(turn) = reserve_turn
            && turn == dst.stats.polls
            && dst.driver_polling
        {
            let Some(slot) = dst.reserve() else {
                return;
            };
            dst.handoff(slot);
            target.signals[slot].notify_one();
        }
        Self::send(&mut src, target, &mut dst, reason, count, now);
    }

    fn send(
        src: &mut Queue,
        target: &Lane,
        dst: &mut Queue,
        reason: Reason,
        count: usize,
        now: Instant,
    ) {
        src.burst.exported(src.stats.polls);
        dst.burst.invalidate();
        Self::move_tasks(src, dst, reason, count, now);
        target.start(dst);
    }

    fn move_tasks(src: &mut Queue, dst: &mut Queue, reason: Reason, count: usize, now: Instant) {
        // Bound time spent holding both locks, even on extreme fanout.
        for _ in 0..count.min(256) {
            // The blocked driver cannot service its hot slot. Include its
            // normal turn in rescues even if producers keep filling the FIFO.
            let mut item = if reason == Reason::Stall {
                src.pop().unwrap()
            } else {
                src.fifo.pop_front().unwrap()
            };
            item.moved = Some(reason);
            dst.push(item, false);
        }
        src.last_move = Some(now);
        src.received = false;
        dst.last_move = Some(now);
        dst.received = true;
        src.stats.batches += 1;
    }
}

impl Core {
    pub fn coordinate(&self) {
        let mut balancer = Balancer::new(self.lanes.len());
        let mut idle = lock(&self.watch.idle);
        let mut quiet = false;
        while !self.stopping.load(Acquire) {
            if idle.all() || quiet {
                quiet = false;
                idle.armed = true;
                idle = self
                    .watch
                    .signal
                    .wait(idle)
                    .unwrap_or_else(|e| e.into_inner());
                idle.armed = false;
                if self.stopping.load(Acquire) {
                    break;
                }
            }
            if !std::mem::take(&mut idle.recalled) {
                let (guard, timeout) = self
                    .watch
                    .signal
                    .wait_timeout(idle, self.config.interval)
                    .unwrap_or_else(|e| e.into_inner());
                idle = guard;
                if !timeout.timed_out() {
                    continue;
                }
            }
            if !idle.all() && !self.stopping.load(Acquire) {
                drop(idle);
                self.watch.checks.fetch_add(1, Relaxed);
                let empty = balancer.check(self, Instant::now());
                idle = lock(&self.watch.idle);
                quiet = empty && !idle.all() && balancer.arm_empty_polls(self, &idle);
            }
        }
    }
}

#[cfg(test)]
mod cooldown_tests {
    use super::*;

    #[test]
    fn a_stall_can_shorten_a_lease_without_reversing_it() {
        let rt = crate::Builder::new_multi_thread()
            .worker_threads(1)
            .stall_threshold(Duration::from_millis(10))
            .cooldown(Duration::from_millis(30))
            .build()
            .unwrap();
        let config = &rt.handle().core.config;
        let start = Instant::now();
        let mut q = Queue {
            last_move: Some(start),
            ..Queue::default()
        };
        let mut now = start + config.stall;
        assert!(q.cooling(now - Duration::from_nanos(1), config, true));
        assert!(!q.cooling(now, config, true));
        assert!(q.cooling(now, config, false));
        assert!(!q.receiving(now, config));
        // A newer transfer resets the short interval, even if the scan
        // started before the transfer.
        q.last_move = Some(now);
        assert!(q.cooling(start, config, true));
        assert!(q.cooling(now, config, true));
        q.received = true;
        now += config.stall;
        assert!(!q.cooling(now, config, true));
        assert!(q.receiving(now, config));
        assert!(!q.receiving(start + config.stall + config.cooldown, config));
    }
}

#[cfg(test)]
mod balance_tests;
#[cfg(test)]
mod quiet_tests;
