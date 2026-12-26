//! Share a finite prefix of siblings with a few named helpers.
//!
//! Only a producer that filled a previously empty queue in one poll qualifies.
//! All tasks remain in ordinary owner queues, so the watchdog, shutdown and
//! metrics need no second task registry. An invitation carries no task reference.

use super::{Balancer, Core, Lane, Queue, Reason};
use crate::lock;
use std::sync::atomic::Ordering::{Acquire, Relaxed};
use std::time::{Duration, Instant};

#[cfg(test)]
mod tests;

const PAIR: usize = 2;
const MAX_HELPERS: usize = 7;
const MIN_SERVICE: Duration = Duration::from_micros(16);
const HISTORY: Duration = Duration::from_millis(16);

#[derive(Clone, Copy)]
pub(super) struct Invitation {
    owner: usize,
    generation: u64,
}

struct Sample {
    start: Instant,
    width: usize,
}

#[derive(Default)]
pub(super) struct Burst {
    producer: u64,
    before: u64,
    pub external_turn: Option<u64>,
    pub check_turn: u64,
    pub invitation: Option<Invitation>,
    last_export: u64,
    sample: Option<Sample>,
    costly: Option<(usize, Instant)>,
    generation: u64,
    remaining: usize,
    shared: bool,
}

impl Burst {
    pub fn invalidate(&mut self) {
        self.invitation = None;
        self.external_turn = None;
        self.check_turn = 0;
        self.remaining = 0;
        self.sample = None;
    }

    pub fn exported(&mut self, turn: u64) {
        self.invalidate();
        self.last_export = turn;
    }

    // A local FIFO removal shrinks the original prefix. A wake or newer
    // sibling can append but never extend it. Hot-slot polls leave it intact.
    pub fn pop_front(&mut self) {
        if self.remaining != 0 {
            self.remaining -= 1;
        }
    }

    pub fn slow(&self, now: Instant) -> bool {
        !self.shared
            && self.remaining >= 2 * PAIR
            && self
                .sample
                .as_ref()
                .is_some_and(|s| now.saturating_duration_since(s.start) >= MIN_SERVICE)
    }
}

impl Core {
    // Called after a nested enqueue. Larger producers can run through many
    // watermarks without returning from poll. Preserve the wide-burst path
    // on the very next sibling after a full 128-item sample.
    pub(super) fn admission(&self, q: &mut Queue, depth: usize) {
        if depth == 1 {
            q.burst.producer = q.stats.polls;
            q.burst.before = q.stats.nested_spawns.wrapping_sub(1);
            return;
        }
        let min = self.config.overload.max(16);
        if depth == min
            && min <= 128
            && q.burst.producer == q.stats.polls
            && q.stats.nested_spawns.wrapping_sub(q.burst.before) == depth as u64
        {
            q.burst.check_turn = q.stats.polls;
        }
        if depth >= 128
            && (depth.is_multiple_of(32) || depth == 129)
            && !(depth == 128 && q.burst.check_turn == q.stats.polls)
        {
            self.offer(q);
        }
    }

    #[cold]
    pub(super) fn after_poll(&self, src: &mut Queue, owner: usize) {
        if let Some(sample) = src.burst.sample.take() {
            let now = Instant::now();
            let costly = now.saturating_duration_since(sample.start) >= MIN_SERVICE;
            src.burst.costly = costly.then_some((sample.width, now));
            if !src.burst.shared {
                if costly {
                    self.share(src, owner, now);
                } else if sample.width == 128 && src.burst.remaining >= 64 {
                    self.offer_chunk(src, 64);
                }
            }
            return;
        }

        let width = src.depth();
        let turn = src.stats.polls;
        if !(self.config.overload.max(16)..=128).contains(&width)
            || src.stats.nested_spawns.wrapping_sub(src.burst.before) != width as u64
            || src.burst.producer != turn
            || src.burst.last_export == turn
            || self.watch.available.load(Relaxed) == usize::MAX
        {
            return;
        }
        src.burst.generation = turn;
        src.burst.remaining = src.fifo.len();
        src.burst.shared = false;
        // One recent sample of the same width can release helpers at the
        // producer boundary. Renew even a successful prediction after two
        // driver turns. The threshold must be met independently each time.
        if let Some((previous, at)) = src.burst.costly.take()
            && width == previous
            && at.elapsed() <= HISTORY
        {
            self.share(src, owner, Instant::now());
        }
        src.burst.sample = Some(Sample {
            start: Instant::now(),
            width,
        });
        src.burst.check_turn = turn.wrapping_add(2);
    }

    #[cold]
    pub(super) fn share(&self, src: &mut Queue, owner: usize, now: Instant) {
        // A previous group may still have a receiver lease on this lane.
        // Only a fresh root taken directly from an otherwise empty inbox
        // can share its *new* siblings during that lease. A wake, transfer
        // or later poll never receives this exception.
        if src.received
            && src.burst.external_turn != Some(src.burst.generation)
            && src.leased(now, self.config.cooldown)
        {
            return;
        }
        let Ok(idle) = self.watch.idle.try_lock() else {
            return;
        };
        let mut targets = [0; MAX_HELPERS];
        let n = idle.owners.len().min(MAX_HELPERS);
        targets[..n].copy_from_slice(&idle.owners[idle.owners.len() - n..]);
        drop(idle);

        // Leave at least one pair with the owner. More than one pair per
        // helper amortizes waking a parked worker when a burst is small.
        let mut slots = (src.burst.remaining / 3).saturating_sub(1);
        for id in targets[..n].iter().rev() {
            if slots == 0 {
                break;
            }
            let target = &self.lanes[*id];
            let Ok(mut dst) = target.queue.try_lock() else {
                continue;
            };
            if dst.closed || dst.active || target.pending.load(Acquire) {
                continue;
            }
            // A parked former sender can accept newly spawned siblings.
            // None of the work it exported is eligible to come back.
            src.burst.shared = true;
            src.dispatch_pair(&mut dst, owner, now);
            target.start(&mut dst);
            slots -= 1;
        }
    }

    // Run once on an empty helper queue before parking, with no lock held.
    // There is no search, retry timer or nested blocking lock acquisition.
    #[cold]
    pub(super) fn take_offered(&self, target: &Lane, invitation: Invitation) {
        let owner = invitation.owner;
        let mut src = lock(&self.lanes[owner].queue);
        let Ok(mut dst) = target.queue.try_lock() else {
            return;
        };
        if dst.closed
            || dst.depth() != 0
            || target.pending.load(Acquire)
            || self.stopping.load(Acquire)
        {
            return;
        }
        src.refill(&mut dst, invitation, Instant::now());
    }
}

impl Queue {
    fn refill(&mut self, dst: &mut Self, invitation: Invitation, now: Instant) {
        if self.closed
            || self.burst.generation != invitation.generation
            || self.burst.remaining < PAIR
            || !self.burst.shared
        {
            return;
        }
        // Keep the original cooldown. Extending it with each pair could
        // delay rescue of an unrelated hot child behind a blocked source.
        let Some(issued) = self.last_move else {
            return;
        };
        if now.saturating_duration_since(issued) <= HISTORY {
            self.dispatch_pair(dst, invitation.owner, now);
            self.last_move = Some(issued);
        }
    }

    fn dispatch_pair(&mut self, dst: &mut Self, owner: usize, now: Instant) {
        // Commit both entries to the ordinary queue before either can run.
        // A blocked helper cannot hide its second task from rescue.
        self.burst.invitation = None;
        self.burst.last_export = self.stats.polls;
        self.burst.remaining -= PAIR;
        dst.burst.invalidate();
        dst.burst.invitation = Some(Invitation {
            owner,
            generation: self.burst.generation,
        });
        Balancer::move_tasks(self, dst, Reason::Overload, PAIR, now);
    }
}
