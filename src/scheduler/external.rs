//! Bound how many consecutive external jobs can be grouped together.
//! These hints never retain a runtime, a job, or an unpublished request.
use super::Core;
use crate::runtime::Id;
use std::cell::Cell;
use std::sync::atomic::Ordering::Acquire;
use std::time::Instant;

#[derive(Clone, Copy)]
struct Burst {
    pool: Id,
    owner: usize,
    issued: usize,
    sampled: Instant,
    history: u32,
    cap: u8,
    grouped: u8,
}

thread_local! {
    static LAST: Cell<Option<Burst>> = const { Cell::new(None) };
}

fn cap(issued: usize, owners: usize, threshold: usize) -> u8 {
    // Start with pairs after observing a pending inbox eight times.
    // Add one request per four issued per owner, up to the configured
    // threshold or 32. This bounds the granularity of a trailing group.
    ((issued / 4 / owners).clamp(1, threshold.min(32) - 1) + 1) as u8
}

impl Core {
    pub(crate) fn end_external_burst() {
        LAST.set(None);
    }

    pub(crate) fn external_owner(&self, next: impl Fn() -> usize) -> usize {
        if self.lanes.len() == 1 {
            return next();
        }
        let Some(mut last) = LAST.get().filter(|s| s.pool == self.id) else {
            let owner = next();
            LAST.set(Some(Burst {
                pool: self.id,
                owner,
                issued: 1,
                sampled: Instant::now(),
                history: 0,
                cap: 2,
                grouped: 1,
            }));
            return owner;
        };
        if last.issued.is_multiple_of(16) {
            // Bound stale history without putting a clock on every submit.
            // A slow stream starts over at this sampling boundary.
            let now = Instant::now();
            if now.duration_since(last.sampled) >= self.config.delay {
                last.issued = 0;
                last.history = 0;
            }
            last.sampled = now;
            last.cap = cap(last.issued, self.lanes.len(), self.config.overload);
        }
        // A hint only. The owner can drain this buffer and a concurrent
        // producer can refill it between our two submissions. Whichever
        // lane we choose still uses the normal immediate publication path.
        let waiting = self.lanes[last.owner].pending.load(Acquire);
        last.history = (last.history << 1) | u32::from(waiting);
        if waiting && last.grouped < last.cap && last.history.count_ones() >= 8 {
            last.grouped += 1;
        } else {
            last.owner = next();
            last.grouped = 1;
        }
        last.issued = last.issued.wrapping_add(1);
        LAST.set(Some(last));
        last.owner
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runtime::{Config, Handle};
    use std::sync::Arc;
    use std::sync::atomic::Ordering::Release;
    use std::time::Duration;

    fn core() -> Arc<Core> {
        Core::new(
            Config {
                threads: Default::default(),
                inbox_interval: 16,
                workers: 4,
                owners: 4,
                cpu_budget: 4,
                stall: Duration::from_secs(1),
                interval: Duration::from_secs(1),
                delay: Duration::from_secs(10),
                cooldown: Duration::from_millis(1),
                overload: 32,
                block_on_batching: true,
                peer_recovery: true,
                #[cfg(feature = "rt")]
                max_blocking: None,
            },
            #[cfg(feature = "rt")]
            None,
        )
    }

    fn issue(core: &Core) -> usize {
        crate::context::root_owner(core, || {
            core.next.fetch_add(1, std::sync::atomic::Ordering::Relaxed) % 4
        })
    }

    #[test]
    fn require_recent_pressure_and_start_with_a_pair() {
        let a = core();
        let b = core();
        for i in 0..32 {
            assert_eq!(issue(&a), i % 4);
        }
        Core::end_external_burst();
        for lane in &a.lanes {
            lane.pending.store(true, Release);
        }
        for i in 0..8 {
            assert_eq!(issue(&a), i % 4);
        }
        assert_eq!(issue(&a), 3);
        assert_eq!(issue(&a), 0);
        a.lanes[0].pending.store(false, Release);
        assert_eq!(issue(&a), 1);
        assert_eq!(issue(&b), 0);
        assert_eq!(issue(&a), 2);
    }

    #[test]
    fn reset_at_guard_and_caller_boundaries_and_after_a_slow_window() {
        let a = core();
        let handle = Handle { core: a.clone() };
        for lane in &a.lanes {
            lane.pending.store(true, Release);
        }
        for _ in 0..16 {
            issue(&a);
        }
        let mut last = LAST.get().unwrap();
        last.sampled -= Duration::from_secs(12);
        LAST.set(Some(last));
        issue(&a);
        let last = LAST.get().unwrap();
        assert_eq!((last.issued, last.history, last.grouped), (1, 1, 1));
        {
            let _guard = handle.enter();
            assert!(LAST.get().is_none());
            let first = issue(&a);
            for i in 1..96 {
                assert_eq!(issue(&a), (first + i) % 4);
            }
        }
        issue(&a);
        handle.block_on(async { assert!(LAST.get().is_none()) });
        assert!(LAST.get().is_none());
    }

    #[test]
    fn groups_grow_only_with_prior_request_count() {
        assert_eq!(cap(0, 4, 32), 2);
        assert_eq!(cap(31, 4, 32), 2);
        assert_eq!(cap(32, 4, 32), 3);
        assert_eq!(cap(128, 8, 32), 5);
        assert_eq!(cap(127, 4, 32), 8);
        assert_eq!(cap(128, 4, 32), 9);
        assert_eq!(cap(31 * 4 * 4, 4, 32), 32);
        assert_eq!(cap(usize::MAX, 4, 2), 2);
        assert_eq!(cap(1024, 8, usize::MAX), 32);
    }
}
