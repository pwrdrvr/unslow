use crate::lock;
use crate::runtime::{Config, Metrics};
use crate::task::{self, JoinHandle, Runnable};
use std::collections::VecDeque;
use std::future::Future;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::*};
use std::sync::{Arc, Condvar, Mutex, Weak};
use std::time::{Duration, Instant};

type Job = Arc<dyn Runnable>;

pub(crate) struct Core {
    pub config: Config,
    lanes: Vec<Arc<Lane>>,
    next: AtomicUsize,
    stopping: AtomicBool,
    watch: Arc<Watch>,
    #[cfg(feature = "tokio")]
    pub driver: Option<tokio::runtime::Handle>,
}

pub(crate) struct Lane {
    pub id: usize,
    stride: usize,
    core: Weak<Core>,
    watch: Arc<Watch>,
    queue: Mutex<Queue>,
    inbox: Mutex<Inbox>,
    pending: AtomicBool,
    completed: AtomicU64,
    signals: Vec<Condvar>,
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
    Stall,
}

struct Ready {
    task: Job,
    epoch: u64,
    placed: u32,
    moved: Option<Reason>,
}

#[derive(Default)]
struct Queue {
    live: Registry,
    batch: Vec<Job>,
    fifo: VecDeque<Ready>,
    hot: Option<Ready>,
    streak: u8,
    // Only the designated driver may dequeue. A superseded driver can finish
    // its current poll, then it parks without consuming another item.
    driver: usize,
    polling: Vec<bool>,
    active: bool,
    closed: bool,
    epoch: u64,
    epoch_start: Option<Instant>,
    last_move: Option<Instant>,
    stats: Metrics,
}

impl Queue {
    fn depth(&self) -> usize {
        self.fifo.len() + usize::from(self.hot.is_some())
    }

    fn push(&mut self, mut ready: Ready, hot: bool) {
        ready.epoch = self.epoch;
        if hot {
            if let Some(old) = self.hot.replace(ready) {
                self.fifo.push_back(old);
            }
        } else {
            self.fifo.push_back(ready);
        }
        self.stats.max_queue = self.stats.max_queue.max(self.depth());
    }

    fn pop(&mut self) -> Option<Ready> {
        // Short direct hand-offs keep a child and its waiting parent hot.
        // Force a FIFO turn after three hand-offs to bound starvation.
        if (self.streak < 3 || self.fifo.is_empty()) && self.hot.is_some() {
            self.streak = self.streak.saturating_add(1);
            self.hot.take()
        } else {
            self.streak = 0;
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

// Accessed only on idle <-> active transitions. The coordinator sleeps
// indefinitely when the entire pool is idle. Workers have no timeout at all.
#[derive(Default)]
struct Watch {
    active: Mutex<usize>,
    signal: Condvar,
    checks: AtomicU64,
}

impl Watch {
    fn activate(&self) {
        let mut active = lock(&self.active);
        *active += 1;
        if *active == 1 {
            self.signal.notify_one();
        }
    }
    fn idle(&self) {
        *lock(&self.active) -= 1;
    }
}

impl Lane {
    fn inject<F>(
        self: &Arc<Self>,
        future: F,
        stopping: &AtomicBool,
    ) -> Result<JoinHandle<F::Output>, F>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        let mut inbox = lock(&self.inbox);
        if stopping.load(Acquire) {
            return Err(future);
        }
        let (task, join) = task::create(self, future);
        if inbox.jobs.is_empty() {
            self.pending.store(true, Release);
        }
        inbox.jobs.push(task);
        let wake = std::mem::take(&mut inbox.sleeping);
        drop(inbox);
        if wake {
            let mut q = lock(&self.queue);
            if !q.closed && self.pending.load(Acquire) {
                self.start(&mut q);
            }
        }
        Ok(join)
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
        let placed = (self.id + self.stride * q.driver) as u32;
        q.stats.spawns += batch.len() as u64;
        for task in batch.drain(..) {
            q.push(
                Ready {
                    task,
                    epoch: 0,
                    placed,
                    moved: None,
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
        if !q.active {
            q.active = true;
            self.watch.activate();
            self.signals[q.driver].notify_one();
            q.stats.activations += 1;
        }
    }

    fn push(&self, task: Job, hot: bool) {
        let mut q = lock(&self.queue);
        if q.closed {
            drop(q);
            task.close();
            return;
        }
        let placed = self.id + self.stride * q.driver;
        q.push(
            Ready {
                task,
                epoch: 0,
                placed: placed as u32,
                moved: None,
            },
            hot,
        );
        self.start(&mut q);
    }

    pub fn enqueue(&self, owner: usize, task: Job, continuation: bool) {
        if owner == self.id {
            self.push(task, continuation);
        } else if let Some(core) = self.core.upgrade() {
            core.lanes[owner].push(task, continuation);
        } else {
            task.close();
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
        self.completed.fetch_add(1, Relaxed);
        if key == usize::MAX {
            return;
        }
        let mut q = lock(&self.queue);
        if !q.closed {
            q.live.remove(key);
        }
    }

    fn next(&self, worker: usize, stopping: &AtomicBool) -> Option<Job> {
        let slot = worker / self.stride;
        let mut q = lock(&self.queue);
        q.polling[slot] = false;
        loop {
            if q.closed || stopping.load(Acquire) {
                return None;
            }
            if q.driver == slot {
                if q.depth() == 0 {
                    self.receive(&mut q, true);
                } else if (q.streak >= 3 || q.stats.polls & 15 == 0) && self.pending.load(Acquire) {
                    self.receive(&mut q, false);
                }
                if let Some(ready) = q.pop() {
                    q.polling[slot] = true;
                    q.stats.polls += 1;
                    if ready.placed as usize != worker {
                        match ready.moved.unwrap_or(Reason::Stall) {
                            Reason::Overload => q.stats.overload_moves += 1,
                            Reason::Delay => q.stats.delay_moves += 1,
                            Reason::Stall => q.stats.stall_moves += 1,
                        }
                    }
                    return Some(ready.task);
                }
                if q.active {
                    q.active = false;
                    self.watch.idle();
                }
            }
            q.stats.parks += 1;
            q = self.signals[slot]
                .wait(q)
                .unwrap_or_else(|e| e.into_inner());
        }
    }
}

impl Core {
    pub fn new(
        config: Config,
        #[cfg(feature = "tokio")] driver: Option<tokio::runtime::Handle>,
    ) -> Arc<Self> {
        let watch = Arc::new(Watch::default());
        Arc::new_cyclic(|core| {
            let lanes = (0..config.owners)
                .map(|id| {
                    let width = (config.workers - id).div_ceil(config.owners);
                    Arc::new(Lane {
                        id,
                        stride: config.owners,
                        core: core.clone(),
                        watch: watch.clone(),
                        completed: AtomicU64::new(0),
                        inbox: Mutex::new(Inbox {
                            jobs: Vec::new(),
                            sleeping: true,
                        }),
                        pending: AtomicBool::new(false),
                        queue: Mutex::new(Queue {
                            polling: vec![false; width],
                            ..Default::default()
                        }),
                        signals: (0..width).map(|_| Condvar::new()).collect(),
                    })
                })
                .collect();
            Core {
                config,
                lanes,
                watch,
                next: AtomicUsize::new(0),
                stopping: AtomicBool::new(false),
                #[cfg(feature = "tokio")]
                driver,
            }
        })
    }

    pub fn submit<F>(&self, worker: Option<usize>, future: F) -> Result<JoinHandle<F::Output>, F>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        let Some(worker) = worker else {
            let id = crate::context::root_owner(self, || {
                self.next.fetch_add(1, Relaxed) % self.lanes.len()
            });
            return self.lanes[id].inject(future, &self.stopping);
        };
        let id = if worker < self.lanes.len() {
            worker
        } else {
            worker % self.lanes.len()
        };
        let lane = &self.lanes[id];
        let mut q = lock(&lane.queue);
        if q.closed || self.stopping.load(Acquire) {
            return Err(future);
        }
        let (task, join) = task::create(lane, future);
        let placed = id + lane.stride * q.driver;
        q.push(
            Ready {
                task,
                epoch: 0,
                placed: placed as u32,
                moved: None,
            },
            true,
        );
        q.stats.spawns += 1;
        q.stats.nested_spawns += 1;
        lane.start(&mut q);
        Ok(join)
    }

    pub fn work(&self, worker: usize) {
        let lane = &self.lanes[worker % self.lanes.len()];
        while let Some(task) = lane.next(worker, &self.stopping) {
            task.run(lane.id);
        }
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
            m.in_poll += q.polling.iter().filter(|&&x| x).count();
            m.spawns += accepted;
            m.nested_spawns += q.stats.nested_spawns;
            m.polls += q.stats.polls;
            m.max_queue = m.max_queue.max(q.stats.max_queue);
            m.activations += q.stats.activations;
            m.parks += q.stats.parks;
            m.batches += q.stats.batches;
            m.handoffs += q.stats.handoffs;
            m.overload_moves += q.stats.overload_moves;
            m.delay_moves += q.stats.delay_moves;
            m.stall_moves += q.stats.stall_moves;
        }
        m
    }

    pub fn close(&self) {
        if self.stopping.swap(true, AcqRel) {
            return;
        }
        {
            // Pair with the wait predicate to avoid a shutdown lost wake.
            let _guard = lock(&self.watch.active);
            self.watch.signal.notify_one();
        }
        // First detach every queue. A destructor may wake tasks on another
        // lane, and must never run under a queue lock or before the cutoff.
        let mut detached = Vec::with_capacity(self.lanes.len());
        for lane in &self.lanes {
            let mut q = lock(&lane.queue);
            q.closed = true;
            lane.receive(&mut q, false);
            let live = std::mem::take(&mut q.live);
            let fifo = std::mem::take(&mut q.fifo);
            let hot = q.hot.take();
            for signal in &lane.signals {
                signal.notify_one();
            }
            detached.push((live, fifo, hot));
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
// read for detecting a stall. A changed sequence always resets the observation.
#[derive(Clone, Copy)]
struct Observation {
    turn: u64,
    since: Instant,
}

impl Observation {
    fn stalled(&mut self, q: &Queue, now: Instant, threshold: Duration) -> bool {
        if !q.polling[q.driver] || self.turn != q.stats.polls {
            self.turn = q.stats.polls;
            self.since = now;
            return false;
        }
        now.saturating_duration_since(self.since) >= threshold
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
    reserves: Vec<(usize, u64)>,
    requests: Vec<Request>,
}

impl Balancer {
    fn new(owners: usize) -> Self {
        Self {
            observed: vec![
                Observation {
                    turn: 0,
                    since: Instant::now()
                };
                owners
            ],
            idle: Vec::with_capacity(owners),
            reserves: Vec::with_capacity(owners),
            requests: Vec::with_capacity(owners),
        }
    }

    fn check(&mut self, core: &Core, now: Instant) {
        self.requests.clear();
        self.idle.clear();
        self.reserves.clear();
        let mut progressing = None;
        let config = &core.config;
        for lane in &core.lanes {
            let Ok(mut q) = lane.queue.try_lock() else {
                continue;
            };
            if q.active && lane.pending.load(Acquire) {
                lane.receive(&mut q, false);
            }
            let stalled = self.observed[lane.id].stalled(&q, now, config.stall);
            q.sample(now, config.delay);
            if q.closed || q.leased(now, config.cooldown) {
                continue;
            }
            if !q.active {
                self.idle.push(lane.id);
                continue;
            }
            if stalled {
                if let Some(slot) = q.polling.iter().position(|&busy| !busy) {
                    if q.depth() == 0 {
                        // Uneven pools may have the only available reserve on
                        // a different stalled lane. Leave it parked until needed.
                        self.reserves.push((lane.id, q.stats.polls));
                        continue;
                    }
                    // One O(1) change leases the entire lane to a parked
                    // reserve. The old poll cannot be interrupted or migrated.
                    q.driver = slot;
                    q.last_move = Some(now);
                    q.stats.handoffs += 1;
                    lane.signals[slot].notify_one();
                } else if q.depth() > 0 {
                    self.requests.push(Request {
                        source: lane.id,
                        turn: q.stats.polls,
                        reason: Reason::Stall,
                    });
                }
            } else {
                // Even a heavily loaded but progressing owner can be the
                // only place left to run a child behind a blocked poll.
                if progressing.is_none_or(|(n, _)| q.depth() < n) {
                    progressing = Some((q.depth(), lane.id));
                }
                if let Some(reason) = q.pressure(config) {
                    self.requests.push(Request {
                        source: lane.id,
                        turn: q.stats.polls,
                        reason,
                    });
                }
            }
        }
        // Stalled polls have priority. A busy-but-progressing lane may accept
        // a rescue if no idle owner remains. Ordinary balancing only uses idle owners.
        for stall in [true, false] {
            for request in self
                .requests
                .iter()
                .filter(|r| (r.reason == Reason::Stall) == stall)
            {
                let destination = self.idle.pop().map(|id| (id, None)).or_else(|| {
                    if !stall {
                        return None;
                    }
                    self.reserves
                        .pop()
                        .map(|(id, turn)| (id, Some(turn)))
                        .or_else(|| progressing.take().map(|(_, id)| (id, None)))
                });
                let Some((destination, reserve_turn)) = destination else {
                    break;
                };
                Self::transfer(core, request, destination, reserve_turn, now);
            }
        }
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
        let Ok(mut dst) = target.queue.try_lock() else {
            return;
        };
        if src.closed
            || dst.closed
            || src.depth() == 0
            || src.leased(now, config.cooldown)
            || dst.leased(now, config.cooldown)
        {
            return;
        }
        let (reason, count) = if request.reason == Reason::Stall {
            if src.stats.polls != request.turn || !src.polling[src.driver] {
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
            && dst.polling[dst.driver]
        {
            let Some(slot) = dst.polling.iter().position(|&busy| !busy) else {
                return;
            };
            dst.driver = slot;
            dst.stats.handoffs += 1;
            target.signals[slot].notify_one();
        }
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
        dst.last_move = Some(now);
        src.stats.batches += 1;
        target.start(&mut dst);
    }
}

impl Core {
    pub fn coordinate(&self) {
        let mut balancer = Balancer::new(self.lanes.len());
        let mut active = lock(&self.watch.active);
        while !self.stopping.load(Acquire) {
            if *active == 0 {
                active = self
                    .watch
                    .signal
                    .wait(active)
                    .unwrap_or_else(|e| e.into_inner());
                continue;
            }
            let (guard, timeout) = self
                .watch
                .signal
                .wait_timeout(active, self.config.interval)
                .unwrap_or_else(|e| e.into_inner());
            active = guard;
            if timeout.timed_out() && *active != 0 && !self.stopping.load(Acquire) {
                drop(active);
                self.watch.checks.fetch_add(1, Relaxed);
                balancer.check(self, Instant::now());
                active = lock(&self.watch.active);
            }
        }
    }
}
