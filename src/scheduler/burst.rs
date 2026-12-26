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
const BLOCK: usize = 64;
const MAX_HELPERS: usize = 7;
const CHEAP: Duration = Duration::from_micros(2);
const COSTLY: Duration = Duration::from_micros(16);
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

#[derive(Clone, Copy, Debug, PartialEq)]
enum Service {
    Cheap,
    Ordinary,
    Costly,
}

struct Previous {
    at: Instant,
    width: usize,
    service: Service,
}

impl Previous {
    // A single extra item above the group limit should not trigger a
    // full distribution. Give up one local slot for each extra item in
    // the previous cheap group, down to one block of retained work.
    fn cheap_reserve(&self, limit: usize) -> usize {
        (2 * limit).saturating_sub(self.width).max(BLOCK)
    }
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
    previous: Option<Previous>,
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
                .is_some_and(|s| now.saturating_duration_since(s.start) >= COSTLY)
    }
}

#[derive(Clone, Copy)]
enum Distribution {
    Pairs(usize),
    Blocks,
}

impl Core {
    // The owner can wait for the poll boundary until there is a full
    // block for each participant. Beyond this, it can send multiple
    // blocks even before the next coordinator sample.
    fn group_limit(&self) -> usize {
        self.config.owners.min(MAX_HELPERS + 1) * BLOCK
    }

    pub(super) fn admission(&self, q: &mut Queue, depth: usize) {
        let turn = q.stats.polls;
        if depth == 1 {
            q.burst.producer = turn;
            q.burst.before = q.stats.nested_spawns.wrapping_sub(1);
            return;
        }
        if depth == self.config.overload.max(16)
            && depth <= self.group_limit()
            && q.burst.producer == turn
            && q.stats.nested_spawns.wrapping_sub(q.burst.before) == depth as u64
        {
            q.burst.check_turn = turn;
        }
        if depth >= 2 * BLOCK && (depth.is_multiple_of(32) || depth == self.group_limit() + 1) {
            self.at_watermark(q, depth, turn);
        }
    }

    #[cold]
    fn at_watermark(&self, q: &mut Queue, depth: usize, turn: u64) {
        let limit = self.group_limit();
        let sent = if q.wide.poll == turn { q.wide.sent } else { 0 };
        let same_producer = q.burst.check_turn == turn
            && q.burst.producer == turn
            && q.stats.nested_spawns.wrapping_sub(q.burst.before) == (depth + sent) as u64;
        let fresh = same_producer && q.burst.last_export != turn;
        if same_producer
            && let Some(prev) = &q.burst.previous
            && prev.service == Service::Cheap
            && prev.width >= limit
            && prev.at.elapsed() <= HISTORY
        {
            if depth < prev.cheap_reserve(limit) + BLOCK {
                return;
            }
            self.offer(q);
        } else if fresh && depth > limit {
            self.distribute(q, Distribution::Blocks, Instant::now());
        } else if !fresh
            || q.burst.previous.as_ref().is_some_and(|prev| {
                prev.service == Service::Ordinary
                    && prev.width >= 2 * BLOCK
                    && prev.at.elapsed() <= HISTORY
            })
        {
            self.offer(q);
        }
        // Keep measuring after a split, without reoffering that prefix.
        if same_producer && q.wide.poll == turn && q.wide.sent != 0 {
            q.burst.check_turn = turn;
        }
    }

    #[cold]
    pub(super) fn after_poll(&self, src: &mut Queue, owner: usize) {
        if let Some(sample) = src.burst.sample.take() {
            self.finish_sample(src, owner, sample, Instant::now());
            return;
        }
        let turn = src.stats.polls;
        let sent = if src.wide.poll == turn {
            src.wide.sent
        } else {
            0
        };
        let width = src.depth() + sent;
        if width < self.config.overload.max(16)
            || (sent == 0 && width >= self.group_limit() + BLOCK)
            || src.stats.nested_spawns.wrapping_sub(src.burst.before) != width as u64
            || src.burst.producer != turn
            || src.depth() < 4
            || (src.burst.last_export == turn && sent == 0)
            || (sent == 0 && self.watch.available.load(Relaxed) == usize::MAX)
        {
            return;
        }
        src.burst.generation = turn;
        src.burst.remaining = if sent == 0 { src.fifo.len() } else { 0 };
        src.burst.shared = sent != 0;
        if let Some(previous) = src.burst.previous.take()
            && sent == 0
            && previous.width == width
            && previous.service == Service::Costly
            && previous.at.elapsed() <= HISTORY
        {
            self.share(src, owner, Instant::now());
        }
        src.burst.sample = Some(Sample {
            start: Instant::now(),
            width,
        });
        src.burst.check_turn = turn.wrapping_add(2);
    }

    fn finish_sample(&self, src: &mut Queue, owner: usize, sample: Sample, now: Instant) {
        let elapsed = now.saturating_duration_since(sample.start);
        let service = if elapsed >= COSTLY {
            Service::Costly
        } else if src.stats.polls.wrapping_sub(src.burst.generation) < 4 {
            // A hot-slot task and the FIFO head may both be cheap, even
            // with alternating costs. Allow one more pair of turns.
            src.burst.sample = Some(sample);
            src.burst.check_turn = src.stats.polls.wrapping_add(2);
            return;
        } else if elapsed < CHEAP {
            Service::Cheap
        } else {
            Service::Ordinary
        };
        src.burst.previous = Some(Previous {
            at: now,
            width: sample.width,
            service,
        });
        if !src.burst.shared {
            if service == Service::Costly {
                self.share(src, owner, now);
                // A concurrent park can make the idle index briefly busy.
                // Do two more useful turns before one last attempt. Neither
                // a partial success nor a fourth-turn miss can rearm it.
                if !src.burst.shared
                    && src.stats.polls.wrapping_sub(src.burst.generation) == 2
                    && src.burst.remaining >= 2 * PAIR
                {
                    src.burst.sample = Some(sample);
                    src.burst.check_turn = src.stats.polls.wrapping_add(2);
                }
            } else if service == Service::Ordinary
                && sample.width >= 2 * BLOCK
                && src.burst.remaining >= BLOCK
            {
                // The first transfer invalidates the offer. Budget all
                // further blocks against the original prefix now, before
                // newer arrivals could extend the apparent queue depth.
                let blocks = (src.burst.remaining / BLOCK).min(MAX_HELPERS);
                for _ in 0..blocks {
                    if !self.offer_chunk(src, BLOCK) || src.depth() < 2 * BLOCK {
                        break;
                    }
                }
            }
        }
    }

    #[cold]
    pub(super) fn share(&self, src: &mut Queue, owner: usize, now: Instant) {
        self.distribute(src, Distribution::Pairs(owner), now);
    }

    #[cold]
    fn distribute(&self, src: &mut Queue, kind: Distribution, now: Instant) {
        let (turn, slots, chunk) = match kind {
            Distribution::Blocks => {
                // Keep the existing wide-producer estimate for subsequent
                // waves. Always leave one full block on this owner.
                let limit = self.group_limit() - BLOCK;
                let size = src
                    .wide
                    .observe(src.stats.polls, src.depth(), self.config.owners)
                    .min(limit);
                (src.stats.polls, (src.depth() - BLOCK) / size, size)
            }
            Distribution::Pairs(_) => (
                src.burst.generation,
                (src.burst.remaining / 3).saturating_sub(1),
                PAIR,
            ),
        };
        // Only a fresh external root can share its new children during a
        // receiver lease. Never return a task from an earlier transfer.
        if src.received
            && src.burst.external_turn != Some(turn)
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

        let mut remaining = slots;
        for id in targets[..n].iter().rev() {
            if remaining == 0 {
                break;
            }
            let target = &self.lanes[*id];
            let Ok(mut dst) = target.queue.try_lock() else {
                continue;
            };
            if dst.closed || dst.active || target.pending.load(Acquire) {
                continue;
            }
            match kind {
                Distribution::Pairs(owner) => {
                    src.burst.shared = true;
                    src.dispatch_pair(&mut dst, owner, now);
                    target.start(&mut dst);
                }
                Distribution::Blocks => {
                    Balancer::send(src, target, &mut dst, Reason::Overload, chunk, now);
                    src.wide.sent += chunk;
                }
            }
            remaining -= 1;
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
