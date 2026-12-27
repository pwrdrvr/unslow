//! Explicit blocking sections. No fallback helper participates in ordinary
//! balancing. A worker that enters a section keeps its current task pinned.

use super::{Core, Lane, Queue, Ready, Reason};
use crate::context::{self, Scope};
use crate::lock;
use crate::runtime::Handle;
use std::sync::Arc;
use std::sync::atomic::Ordering::Acquire;
use std::task::Poll;
use std::thread;

#[derive(Default)]
pub(super) struct Helpers {
    pub(super) threads: Vec<thread::JoinHandle<()>>,
    pub(super) polling: usize,
    blocked: usize,
}

impl Queue {
    #[inline]
    pub(super) fn needs_helper(&self) -> bool {
        self.helpers.as_ref().is_some_and(|h| h.polling < h.blocked)
    }
}

pub(crate) struct Loan(Arc<Lane>);

impl Drop for Loan {
    fn drop(&mut self) {
        let mut q = lock(&self.0.queue);
        q.helpers.as_mut().unwrap().blocked -= 1;
        // A helper already in user code can finish that poll. Waiting here
        // could deadlock with a task that needs this caller to resume.
    }
}

impl Core {
    pub(crate) fn lend(self: &Arc<Self>, worker: usize, helper: bool) -> Option<Loan> {
        let lane = &self.lanes[worker % self.lanes.len()];
        let mut q = lock(&lane.queue);
        if q.closed || self.stopping.load(Acquire) {
            return None;
        }
        if !helper {
            // The watchdog might already have handed this worker's queue
            // to a reserve. Only a current driver can make that handoff.
            if q.driver != worker / lane.stride {
                return None;
            }
            if let Some(spare) = q.reserve() {
                q.handoff(spare);
                lane.signals[spare].notify_one();
                return None;
            }
        }
        // Reserve slots retain their ordinary identities. Explicit blocking
        // beyond that capacity uses a separate, lazily allocated wait set.
        // Registration and the shutdown cutoff share the queue lock.
        q.burst.invalidate();
        let helpers = q.helpers.get_or_insert_with(Box::default);
        if helpers.threads.len() == helpers.blocked {
            let handle = Handle { core: self.clone() };
            let home = lane.clone();
            let thread = self
                .config
                .threads
                .worker(format!(
                    "unslow-replacement-{}-{}",
                    lane.id, helpers.blocked
                ))
                .spawn(move || home.assist(handle));
            match thread {
                Ok(t) => helpers.threads.push(t),
                Err(e) => {
                    drop(q);
                    panic!("could not start a replacement worker: {e}");
                }
            }
        }
        helpers.blocked += 1;
        lane.helper_ready.notify_one();
        Some(Loan(lane.clone()))
    }

    pub(crate) fn is_replacement(&self, id: thread::ThreadId) -> bool {
        self.lanes.iter().any(|lane| {
            lock(&lane.queue)
                .helpers
                .as_ref()
                .is_some_and(|h| h.threads.iter().any(|t| t.thread().id() == id))
        })
    }

    // Called after every lane is closed, before joining any thread.
    pub(crate) fn take_replacements(&self) -> Vec<thread::JoinHandle<()>> {
        let mut result = Vec::new();
        for lane in &self.lanes {
            if let Some(h) = &mut lock(&lane.queue).helpers {
                result.append(&mut h.threads);
            }
        }
        result
    }
}

impl Lane {
    fn assist(&self, handle: Handle) {
        let _scope = context::guard(&handle, Scope::Helper(self.id));
        let core = &handle.core;
        core.config
            .threads
            .run(|| core.drive(|| self.assist_once(core)));
    }

    fn assist_once(&self, core: &Core) -> Poll<()> {
        let stopped = &core.stopping;
        let mut before_wait = true;
        let mut q = lock(&self.queue);
        loop {
            if q.closed || stopped.load(Acquire) {
                return Poll::Ready(());
            }
            if q.needs_helper() {
                if q.depth() == 0 {
                    self.receive(&mut q, true);
                } else if self.inbox_due(&q) {
                    self.receive(&mut q, false);
                }
                if let Some(ready) = q.pop() {
                    // The driver retains the right to finish its old poll.
                    // An explicit helper never modifies driver_polling or
                    // writes the reserve map.
                    q.burst.invalidate();
                    q.helpers.as_mut().unwrap().polling += 1;
                    q.stats.polls += 1;
                    let slot = q.driver;
                    q.workers[slot].polls += 1;
                    match ready.moved.unwrap_or(Reason::Stall) {
                        Reason::Stall => q.stats.stall_moves += 1,
                        Reason::Delay => q.stats.delay_moves += 1,
                        Reason::Overload => q.stats.overload_moves += 1,
                    }
                    drop(q);
                    let yielded = ready.task.run(self.id);
                    q = lock(&self.queue);
                    q.helpers.as_mut().unwrap().polling -= 1;
                    if let Some(task) = yielded {
                        if q.closed || stopped.load(Acquire) {
                            drop(q);
                            task.close();
                            return Poll::Ready(());
                        }
                        let slot = q.driver;
                        q.workers[slot].scheduled += 1;
                        q.push(
                            Ready {
                                task,
                                epoch: 0,
                                placed: (self.id + self.stride * slot) as u32,
                                moved: None,
                                isolated_root: false,
                            },
                            false,
                        );
                        self.start(&mut q);
                    }
                    return Poll::Pending;
                }
            }
            if before_wait && let Some(park) = &core.config.threads.park {
                drop(q);
                crate::runtime::Threads::invoke(park);
                q = lock(&self.queue);
                before_wait = false;
                continue;
            }
            q.stats.parks += 1;
            q = self.helper_ready.wait(q).unwrap_or_else(|e| e.into_inner());
            before_wait = true;
            if let Some(wake) = &core.config.threads.unpark {
                drop(q);
                crate::runtime::Threads::invoke(wake);
                q = lock(&self.queue);
            }
        }
    }
}
