//! The caller owns no tasks between calls. The same inbox, hot slot, FIFO
//! and dormant registry as a pool lane retain the entire schedule.

use super::{Lane, Queue, Ready};
use crate::context::{self, Scope};
use crate::lock;
use crate::runtime::Handle;
use std::future::Future;
use std::pin::pin;
use std::sync::atomic::{AtomicBool, Ordering::*};
use std::sync::{Arc, Weak};
use std::task::{Context, Poll, Wake, Waker};

// Each caller has its own root and wake bit. A shared condition variable
// covers root wakes, task arrival and release of the right to run tasks.
struct Root {
    lane: Weak<Lane>,
    ready: AtomicBool,
}

impl Wake for Root {
    fn wake(self: Arc<Self>) {
        self.wake_by_ref();
    }

    fn wake_by_ref(self: &Arc<Self>) {
        if !self.ready.swap(true, Release)
            && let Some(lane) = self.lane.upgrade()
        {
            // Pair with the final ready check under the queue lock. A
            // notify_one could wake a caller that cannot poll this root.
            let _q = lock(&lane.queue);
            lane.signals[0].notify_all();
        }
    }
}

struct Driver<'a>(&'a Lane);

impl Drop for Driver<'_> {
    fn drop(&mut self) {
        let mut q = lock(&self.0.queue);
        q.caller_driving = false;
        q.workers[0].finish();
        self.0.signals[0].notify_all();
    }
}

impl Lane {
    fn caller_next(&self, q: &mut Queue) -> Option<Ready> {
        // Match the pool's bounded admission of concurrent submissions.
        if q.depth() == 0 {
            self.receive(q, true);
        } else if (q.streak >= 3 || q.stats.polls & 15 == 0) && self.pending.load(Acquire) {
            self.receive(q, false);
        }
        let ready = q.pop();
        if ready.is_some() {
            q.driver_polling = true;
            q.stats.polls += 1;
            q.workers[0].dispatch();
        } else {
            q.active = false;
            #[cfg(feature = "tokio")]
            q.signal_driver();
        }
        ready
    }
}

// Called only through a borrowed Runtime. Its drop (and thus queue close)
// cannot race this loop. Never hold the queue lock across either kind of poll.
pub(crate) fn block_on<F: Future>(handle: &Handle, future: F) -> F::Output {
    context::assert_can_block();
    let _scope = context::guard(handle, Scope::Caller);
    let lane = &handle.core.lanes[0];
    let root = Arc::new(Root {
        lane: Arc::downgrade(lane),
        ready: AtomicBool::new(true),
    });
    let waker = Waker::from(root.clone());
    let mut cx = Context::from_waker(&waker);
    let mut future = pin!(future);
    let mut driver = None;
    let mut child_turn = false;
    handle.core.drive(|| {
        let mut q = lock(&lane.queue);
        loop {
            if !q.caller_driving {
                q.caller_driving = true;
                q.workers[0].thread = Some(std::thread::current().id());
                driver = Some(Driver(lane));
            }
            if !std::mem::take(&mut child_turn) && root.ready.swap(false, Acquire) {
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
                    q.driver_polling = false;
                    // A wake during poll can be the only reference to a task.
                    // Publish it before the root can return or unwind.
                    if let Some(task) = yielded {
                        q.workers[0].scheduled += 1;
                        q.push(
                            Ready {
                                task,
                                epoch: 0,
                                placed: 0,
                                moved: None,
                                isolated_root: false,
                            },
                            false,
                        );
                    }
                    return Poll::Pending;
                }
            }
            // The driver may have exited while this caller was polling its
            // root. In that case compete for ownership again instead of sleeping.
            if q.caller_driving && !root.ready.load(Acquire) {
                q.stats.parks += 1;
                if driver.is_some() {
                    q.workers[0].park();
                }
                q = lane.signals[0].wait(q).unwrap_or_else(|e| e.into_inner());
                if driver.is_some() {
                    q.workers[0].wake();
                }
            }
        }
    })
}
