//! The caller owns no tasks between calls. The same inbox, hot slot, FIFO
//! and dormant registry as a pool lane retain the entire schedule.

use super::{Lane, Queue, Ready};
use crate::context::{self, Scope};
use crate::lock;
use crate::runtime::Handle;
use std::future::Future;
use std::pin::pin;
use std::sync::atomic::{AtomicU8, Ordering::*};
use std::sync::{Arc, Weak};
use std::task::{Context, Poll, Wake, Waker};

// Only the caller can arm its root. A waker that arrives earlier leaves
// READY for the caller to consume without locking or entering the kernel.
const IDLE: u8 = 0;
const READY: u8 = 1;
const ARMED: u8 = 2;
struct Root {
    lane: Weak<Lane>,
    state: AtomicU8,
}

impl Root {
    fn take_ready(&self) -> bool {
        self.state.swap(IDLE, Acquire) == READY
    }

    fn arm(&self) -> bool {
        // The queue lock covers this transition through Condvar::wait.
        // Never overwrite a wake between the earlier check and this CAS.
        self.state
            .compare_exchange(IDLE, ARMED, Relaxed, Relaxed)
            .is_ok()
    }

    fn disarm(&self) {
        // A task or another caller may have signalled the shared condvar.
        // Preserve a concurrent wake of our own root.
        let _ = self.state.compare_exchange(ARMED, IDLE, Relaxed, Relaxed);
    }

    fn mark_ready(&self) -> bool {
        self.state.swap(READY, Release) == ARMED
    }
}

impl Wake for Root {
    fn wake(self: Arc<Self>) {
        self.wake_by_ref();
    }

    fn wake_by_ref(self: &Arc<Self>) {
        if self.mark_ready()
            && let Some(lane) = self.lane.upgrade()
        {
            // Pair with the final ready check under the queue lock. A
            // notify_one could wake a caller that cannot poll this root.
            let mut q = lock(&lane.queue);
            lane.signal_callers(&mut q);
        }
    }
}

struct Driver<'a>(&'a Lane);

impl Drop for Driver<'_> {
    fn drop(&mut self) {
        let mut q = lock(&self.0.queue);
        q.caller_driving = false;
        q.workers[0].finish();
        self.0.signal_callers(&mut q);
    }
}

impl Lane {
    pub(super) fn signal_callers(&self, q: &mut Queue) {
        if std::mem::take(&mut q.caller_waiting) {
            self.signals[0].notify_all();
        }
    }

    fn caller_next(&self, q: &mut Queue) -> Option<Ready> {
        // Match the pool's bounded admission of concurrent submissions.
        if q.depth() == 0 {
            self.receive(q, true);
        } else if self.inbox_due(q) {
            self.receive(q, false);
        }
        let ready = q.pop();
        if ready.is_some() {
            q.driver_polling = true;
            q.stats.polls += 1;
            q.workers[0].dispatch();
        } else {
            q.active = false;
            #[cfg(feature = "rt")]
            q.signal_driver();
        }
        ready
    }
}

impl Queue {
    fn finish_turn(&mut self, yielded: Option<super::Job>) {
        self.driver_polling = false;
        // A wake during poll can be the only reference to a task.
        // Publish it before the root can return or unwind.
        if let Some(task) = yielded {
            self.requeue(task, 0);
        }
    }
}

#[cfg(feature = "rt")]
pub(crate) enum Turn {
    Yield,
    Stop,
}

// Only one stock adapter can poll this queue. A root waiting for the
// Tokio core must never independently poll a task while that core is
// about to advance time. The adapter owns no user futures across turns.
#[cfg(feature = "rt")]
pub(crate) fn clock_turn(
    core: &Weak<super::Core>,
    cx: &mut Context<'_>,
    remaining: &mut Option<usize>,
) -> Poll<Turn> {
    let Some(core) = core.upgrade() else {
        return Poll::Ready(Turn::Stop);
    };
    let handle = Handle { core };
    let lane = &handle.core.lanes[0];
    let waker = cx.waker().clone();
    let mut q = lock(&lane.queue);
    q.workers[0].thread = Some(std::thread::current().id());
    let Some(ready) = lane.caller_next(&mut q) else {
        *remaining = None;
        q.workers[0].finish();
        // caller_next armed the inbox while holding the queue lock.
        // An injector must acquire this lock after releasing its inbox
        // lock. A dormant wake pushes under this lock directly. Neither
        // can miss this registration. Never call a waker under the lock.
        let old = q.clock_waiter.replace(waker);
        drop(q);
        drop(old);
        return Poll::Pending;
    };
    drop(q);
    let yielded = {
        let _worker = context::guard(&handle, Scope::Worker(0));
        ready.task.run(0)
    };
    #[cfg(tokio_unstable)]
    if handle.core.stopping.load(Acquire) {
        // Returning drops the watch sender and releases all waiting roots.
        if let Some(job) = yielded {
            job.close();
        }
        return Poll::Ready(Turn::Stop);
    }
    let mut q = lock(&lane.queue);
    // A self-wake goes to the back of the lane. Allow at most as many
    // additional dispatches as there are other jobs ready right now
    // before deferring the adapter. A hot wake can change their order.
    // Later arrivals cannot extend the limit. Tokio can still check the
    // reactor earlier at its configured event interval.
    if yielded.is_some() && remaining.is_none() {
        *remaining = Some(q.depth());
    }
    q.finish_turn(yielded);
    drop(q);
    if let Some(left) = remaining {
        if *left == 0 {
            *remaining = None;
            return Poll::Ready(Turn::Yield);
        }
        *left -= 1;
    }
    // Give Tokio a runnable task until we observe an empty lane. The
    // first empty turn parks without another wake or a polling timer.
    waker.wake();
    Poll::Pending
}

// Called only through a borrowed Runtime. Its drop (and thus queue close)
// cannot race this loop. Never hold the queue lock across either kind of poll.
pub(crate) fn block_on<F: Future>(handle: &Handle, future: F) -> F::Output {
    context::assert_can_block();
    let _scope = context::guard(handle, Scope::Caller);
    let lane = &handle.core.lanes[0];
    let root = Arc::new(Root {
        lane: Arc::downgrade(lane),
        state: AtomicU8::new(READY),
    });
    let waker = Waker::from(root.clone());
    let mut cx = Context::from_waker(&waker);
    let mut future = pin!(future);
    let mut driver = None;
    let mut child_turn = false;
    handle.core.drive(|| {
        let mut before_wait = true;
        let mut q = lock(&lane.queue);
        loop {
            if !q.caller_driving {
                q.caller_driving = true;
                q.workers[0].thread = Some(std::thread::current().id());
                driver = Some(Driver(lane));
            }
            if !std::mem::take(&mut child_turn) && root.take_ready() {
                drop(q);
                if let Poll::Ready(output) = future.as_mut().poll(&mut cx) {
                    return Poll::Ready(output);
                }
                child_turn = true;
                return Poll::Pending;
            }
            if driver.is_some() {
                // Alternate a self-waking root with at least one runnable task.
                // A self-waking task must likewise never starve a ready root.
                if let Some(ready) = lane.caller_next(&mut q) {
                    drop(q);
                    let yielded = {
                        let _worker = context::guard(handle, Scope::Worker(0));
                        ready.task.run(0)
                    };
                    q = lock(&lane.queue);
                    q.finish_turn(yielded);
                    return Poll::Pending;
                }
            }
            // The driver may have exited while this caller was polling its
            // root. In that case compete for ownership again instead of sleeping.
            if q.caller_driving && root.state.load(Acquire) != READY {
                if driver.is_some()
                    && before_wait
                    && let Some(park) = &handle.core.config.threads.park
                {
                    drop(q);
                    park();
                    q = lock(&lane.queue);
                    before_wait = false;
                    continue;
                }
                if !root.arm() {
                    continue;
                }
                q.caller_waiting = true;
                q.stats.parks += 1;
                if driver.is_some() {
                    q.workers[0].park();
                }
                q = lane.signals[0].wait(q).unwrap_or_else(|e| e.into_inner());
                root.disarm();
                if driver.is_some() {
                    q.workers[0].wake();
                    before_wait = true;
                    if let Some(wake) = &handle.core.config.threads.unpark {
                        drop(q);
                        wake();
                        q = lock(&lane.queue);
                    }
                }
            }
        }
    })
}

#[cfg(test)]
mod root_tests {
    use super::*;

    #[test]
    fn readiness_can_only_be_consumed_by_the_caller() {
        let root = Root {
            lane: Weak::new(),
            state: AtomicU8::new(READY),
        };
        assert!(root.take_ready());

        // Notification after the initial check prevents sleeping.
        assert!(!root.mark_ready());
        assert!(!root.arm());
        assert!(root.take_ready());

        // Only the first wake of a parked caller needs to signal.
        assert!(root.arm());
        assert!(root.mark_ready());
        assert!(!root.mark_ready());
        root.disarm();
        assert!(root.take_ready());
        assert!(!root.take_ready());

        // Unrelated signal. A later wake need not signal again.
        assert!(root.arm());
        root.disarm();
        assert!(!root.mark_ready());
        assert!(root.take_ready());
    }
}
