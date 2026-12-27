//! Keep worker accounting under the queue lock that already owns each turn.
//! Two timestamps per busy interval avoid reading a clock per poll.

use super::{Core, Queue};
use crate::lock;
use crate::runtime::Metrics;
use std::sync::atomic::Ordering::Relaxed;
use std::thread::ThreadId;
use std::time::{Duration, Instant};

#[derive(Default)]
pub(super) struct Worker {
    pub(super) thread: Option<ThreadId>,
    pub(super) polls: u64,
    pub(super) scheduled: u64,
    parks: u64,
    wakeups: u64,
    empty: u64,
    pub(super) since: Option<Instant>,
    busy: Duration,
    pub(super) exchange: Option<super::rejoin::Exchange>,
}

impl Worker {
    #[inline]
    pub(super) fn dispatch(&mut self) {
        self.polls += 1;
        self.since.get_or_insert_with(Instant::now);
    }

    pub(super) fn finish(&mut self) {
        if let Some(start) = self.since.take() {
            self.busy += start.elapsed();
        }
    }

    pub(super) fn park(&mut self) {
        if self.since.is_none() {
            self.empty += 1;
        }
        self.finish();
        self.parks += 1;
    }

    pub(super) fn wake(&mut self) {
        self.wakeups += 1;
    }

    fn elapsed(&self) -> Duration {
        self.busy + self.since.map_or(Duration::ZERO, |start| start.elapsed())
    }
}

impl Core {
    pub(crate) fn active_caller(&self) -> bool {
        let q = lock(&self.lanes[0].queue);
        q.caller_driving && q.workers[0].thread == Some(std::thread::current().id())
    }

    pub(crate) fn disable_hot_slot(&self) {
        for lane in &self.lanes {
            lock(&lane.queue).fifo_only = true;
        }
    }

    fn task_counts(&self) -> (u64, usize) {
        let mut spawned = 0;
        let mut live = 0;
        for lane in &self.lanes {
            let q = lock(&lane.queue);
            let accepted = q.stats.spawns + lock(&lane.inbox).jobs.len() as u64;
            spawned += accepted;
            live += accepted.saturating_sub(lane.completed.load(Relaxed)) as usize;
        }
        (spawned, live)
    }
}

impl Metrics {
    // In caller-driven mode the actual sleep belongs to Tokio's reactor.
    // An empty adapter turn alone is not a park (the root can be runnable).
    #[cfg(all(feature = "tokio", target_has_atomic = "64"))]
    fn reactor(&self, index: usize) -> Option<tokio::runtime::RuntimeMetrics> {
        let h = self.source.as_ref()?;
        h.core.caller_clock.get()?;
        assert_eq!(index, 0, "invalid worker index");
        h.core.driver.as_ref().map(|d| d.metrics())
    }

    fn worker<T>(&self, index: usize, f: impl FnOnce(&Worker, &Queue, usize) -> T) -> T {
        assert!(index < self.num_workers(), "invalid worker index");
        let handle = self.source.as_ref().expect("no runtime attached");
        let lane = &handle.core.lanes[index % self.owners];
        let q = lock(&lane.queue);
        let slot = index / self.owners;
        f(&q.workers[slot], &q, slot)
    }

    /// Live tasks, including queued tasks and suspended futures. Samples
    /// the owners in order, so a running pool can change during the read.
    pub fn num_alive_tasks(&self) -> usize {
        self.source
            .as_ref()
            .map_or(self.live, |h| h.core.task_counts().1)
    }

    /// Total tasks accepted since the runtime started, including submissions
    /// still waiting in an external inbox.
    pub fn spawned_tasks_count(&self) -> u64 {
        self.source
            .as_ref()
            .map_or(self.spawns, |h| h.core.task_counts().0)
    }

    /// Total submissions waiting in external inboxes. Each owner has its own.
    pub fn global_queue_depth(&self) -> usize {
        self.source.as_ref().map_or(0, |h| {
            h.core.lanes.iter().map(|l| lock(&l.inbox).jobs.len()).sum()
        })
    }

    /// Jobs waiting on the queue this worker currently drives.
    pub fn worker_local_queue_depth(&self, index: usize) -> usize {
        self.worker(
            index,
            |_, q, slot| if q.driver == slot { q.depth() } else { 0 },
        )
    }

    /// External submissions and wakes from outside this executor.
    pub fn remote_schedule_count(&self) -> u64 {
        self.source.as_ref().map_or(0, |h| {
            h.core
                .lanes
                .iter()
                .map(|l| {
                    let q = lock(&l.queue);
                    q.stats.spawns - q.stats.nested_spawns - q.caller_submissions
                        + q.remote_wakes
                        + lock(&l.inbox).jobs.len() as u64
                })
                .sum()
        })
    }

    /// Last thread recorded driving this worker. The caller can change
    /// between calls to a current-thread runtime.
    pub fn worker_thread_id(&self, index: usize) -> Option<ThreadId> {
        #[cfg(all(feature = "tokio", tokio_unstable, target_has_atomic = "64"))]
        if let Some(driver) = self.reactor(index) {
            return driver.worker_thread_id(index);
        }
        self.worker(index, |w, _, _| w.thread)
    }

    /// Number of runnable dequeues, including cancellation turns.
    pub fn worker_poll_count(&self, index: usize) -> u64 {
        self.worker(index, |w, _, _| w.polls)
    }

    /// Local submissions, self-wakes and worker-originated resumptions
    /// placed on this worker's queue.
    pub fn worker_local_schedule_count(&self, index: usize) -> u64 {
        self.worker(index, |w, _, _| w.scheduled)
    }

    /// Entries into a condition wait, including the initial wait.
    pub fn worker_park_count(&self, index: usize) -> u64 {
        #[cfg(all(feature = "tokio", target_has_atomic = "64"))]
        if let Some(metrics) = self.reactor(index) {
            return metrics.worker_park_count(index);
        }
        self.worker(index, |w, _, _| w.parks)
    }

    /// Wait entries plus returns.
    pub fn worker_park_unpark_count(&self, index: usize) -> u64 {
        #[cfg(all(feature = "tokio", target_has_atomic = "64"))]
        if let Some(metrics) = self.reactor(index) {
            return metrics.worker_park_unpark_count(index);
        }
        self.worker(index, |w, _, _| w.parks + w.wakeups)
    }

    /// Waits with no intervening work, including the initial idle park.
    pub fn worker_noop_count(&self, index: usize) -> u64 {
        #[cfg(all(feature = "tokio", tokio_unstable, target_has_atomic = "64"))]
        if let Some(driver) = self.reactor(index) {
            return driver.worker_noop_count(index);
        }
        self.worker(index, |w, _, _| w.empty)
    }

    /// Wall time from the first dequeue of each active interval to park
    /// or exit. Includes dispatch overhead and time blocked inside a poll.
    pub fn worker_total_busy_duration(&self, index: usize) -> Duration {
        self.worker(index, |w, _, _| w.elapsed())
    }

    /// Cumulative busy time divided by runnable dequeues. This includes
    /// scheduler overhead and uses no per-poll clock on the fast path.
    pub fn worker_mean_poll_time(&self, index: usize) -> Duration {
        self.worker(index, |w, _, _| {
            if w.polls == 0 {
                Duration::ZERO
            } else {
                Duration::from_nanos((w.elapsed().as_nanos() / w.polls as u128) as u64)
            }
        })
    }

    /// Always zero. Owners never steal. See [`Self::moves`] for handoffs.
    pub fn worker_steal_count(&self, index: usize) -> u64 {
        assert!(index < self.num_workers());
        0
    }

    /// Always zero because no worker initiates a steal.
    pub fn worker_steal_operations(&self, index: usize) -> u64 {
        self.worker_steal_count(index)
    }

    /// Always zero. Local queues grow without spilling to a global queue.
    pub fn worker_overflow_count(&self, index: usize) -> u64 {
        assert!(index < self.num_workers());
        0
    }

    /// Readiness events recorded by the optional Tokio driver.
    #[cfg(all(tokio_unstable, feature = "tokio", target_has_atomic = "64"))]
    pub fn io_driver_ready_count(&self) -> u64 {
        self.source
            .as_ref()
            .and_then(|h| h.core.driver.as_ref())
            .map_or(0, |d| d.metrics().io_driver_ready_count())
    }
}
