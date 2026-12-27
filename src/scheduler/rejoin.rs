//! A blocked poll can force a communicating pair apart. Before changing
//! the receiver's next placement, look for measured waiting on replies.
//! All observations live under the sending worker's normal lane lock.
//! A failed placement releases the sender's queue before falling back to
//! the peer's current owner.
use super::{Core, Job, Lane, Queue, Ready, Reason};
use crate::{context, task};
use std::num::NonZeroU64;
use std::sync::Arc;
use std::sync::atomic::Ordering::Acquire;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, PartialEq, Eq)]
struct Pair {
    sender: NonZeroU64,
    peer: NonZeroU64,
    other: usize,
    transfer: Instant,
}

pub(super) struct Exchange {
    pair: Pair,
    queued: Duration,
    replies: u8,
    response: Option<(u64, Instant)>,
}

impl Queue {
    // Only an earlier cross-owner wake creates this state. A self-wake,
    // timer or cancellation does not establish reciprocal dependence.
    pub(super) fn response(&mut self, wake: bool, target: NonZeroU64) {
        let worker = &mut self.workers[self.driver];
        let Some(exchange) = worker.exchange.as_mut() else {
            return;
        };
        if !wake || exchange.pair.sender != target || task::current() != Some(exchange.pair.peer) {
            worker.exchange = None;
        } else if worker.since.is_none() {
            // The owner finished its previous busy interval and armed a wait.
            // Its next dispatch already timestamps the start of a new one.
            exchange.response = Some((self.stats.polls, Instant::now()));
        }
    }

    // Count only the first dequeue of a busy interval, followed by a
    // wake to the very same task. A distinct peer, lane or transfer
    // starts an independent sample.
    fn repeated(&mut self, pair: Pair, delay: Duration) -> bool {
        let mut state = self.workers[self.driver]
            .exchange
            .take()
            .filter(|p| p.pair == pair)
            .unwrap_or(Exchange {
                pair,
                queued: Duration::ZERO,
                replies: 0,
                response: None,
            });
        if let Some((turn, issued)) = state.response.take()
            && self.stats.polls.wrapping_sub(turn) == 1
            && let Some(start) = self.workers[self.driver].since
            && start > issued
        {
            state.queued = state.queued.saturating_add(start.duration_since(issued));
            state.replies = state.replies.saturating_add(1);
            if state.replies >= 8 && state.queued >= delay {
                return true;
            }
        }
        self.workers[self.driver].exchange = Some(state);
        false
    }
}

impl Lane {
    pub(super) fn rejoin(&self, core: &Arc<Core>, owner: usize, task: Job) -> Result<(), Job> {
        let Some(worker) = context::primary_worker(core) else {
            return Err(task);
        };
        let here = worker % self.stride;
        if here == owner {
            return Err(task);
        }
        let Some(sender) = task::current() else {
            return Err(task);
        };
        let lane = &core.lanes[here];
        // No waiting or probing. The sender is the only candidate.
        let Ok(mut q) = lane.queue.try_lock() else {
            return Err(task);
        };
        let Some(transfer) = q.last_move else {
            return Err(task);
        };
        let slot = worker / self.stride;
        if q.driver != slot
            || !q.driver_polling
            || q.closed
            || q.depth() != 0
            || q.needs_helper()
            || q.helpers.as_ref().is_some_and(|h| h.polling > 0)
            || lane.pending.load(Acquire)
        {
            return Err(task);
        }
        let pair = Pair {
            sender,
            peer: task.id(),
            other: owner,
            transfer,
        };
        if !q.repeated(pair, core.config.delay) || q.leased(Instant::now(), core.config.cooldown) {
            return Err(task);
        }
        // Count a move only if the next dequeue actually changes lanes.
        // Do not extend the general cooldown. A sender that starts blocking
        // right after this wake may need immediate help from the old lane.
        q.push(
            Ready {
                task,
                epoch: 0,
                placed: owner as u32,
                moved: Some(Reason::Peer),
                isolated_root: false,
            },
            true,
        );
        q.workers[slot].scheduled += 1;
        lane.start(&mut q);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lane() -> Queue {
        Queue {
            workers: vec![Default::default(), Default::default()].into_boxed_slice(),
            ..Queue::default()
        }
    }

    fn pair() -> Pair {
        Pair {
            sender: NonZeroU64::new(101).unwrap(),
            peer: NonZeroU64::new(202).unwrap(),
            other: 2,
            transfer: Instant::now(),
        }
    }

    fn observe(q: &mut Queue, p: Pair, us: u64, intervening: bool) -> bool {
        let slot = q.driver;
        let worker = &mut q.workers[slot];
        let issued = Instant::now();
        worker.exchange.as_mut().unwrap().response = Some((q.stats.polls, issued));
        worker.since = Some(issued + Duration::from_micros(us));
        q.stats.polls += 1 + u64::from(intervening);
        q.repeated(p, Duration::from_micros(500))
    }

    #[test]
    fn both_sample_count_and_sum_must_clear_thresholds() {
        let p = pair();
        let mut q = lane();
        for us in [25, 500] {
            assert!(!q.repeated(p, Duration::ZERO));
            for _ in 0..7 {
                assert!(!observe(&mut q, p, us, false));
            }
            for _ in 0..16 {
                assert!(!observe(&mut q, p, 500, true));
            }
            assert!(observe(&mut q, p, 325, false));
            assert!(q.workers[0].exchange.is_none());
        }
    }

    #[test]
    fn do_not_pool_observations_between_different_conversations() {
        let p = pair();
        for replacement in [
            Pair {
                sender: p.peer,
                ..p
            },
            Pair {
                peer: p.sender,
                ..p
            },
            Pair {
                other: p.other + 1,
                ..p
            },
            Pair {
                transfer: p.transfer + Duration::from_secs(1),
                ..p
            },
        ] {
            let mut q = lane();
            assert!(!q.repeated(p, Duration::ZERO));
            for _ in 0..7 {
                assert!(!observe(&mut q, p, 200, false));
            }
            assert!(!observe(&mut q, replacement, 500, false));
            assert_eq!(q.workers[0].exchange.as_ref().unwrap().replies, 0);
            q.driver = 1;
            assert!(!q.repeated(p, Duration::ZERO));
        }
    }
}
