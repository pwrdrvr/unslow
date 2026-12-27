//! Optional backpressure on the dedicated Tokio driver of a one-owner pool.

use super::{Core, Lane, Queue};
use crate::lock;
use std::cell::Cell;
use std::sync::{Arc, Condvar, OnceLock, Weak};
use std::time::Duration;

const MIN_READY: usize = 24;
const WAIT: Duration = Duration::from_micros(64);

thread_local! {
    // Identity only. We never dereference the pointer. The driver's callback
    // holds an Arc to its own gate for the lifetime of the driver thread.
    static SOURCE: Cell<*const IoGate> = const { Cell::new(std::ptr::null()) };
}

#[derive(Default)]
pub(crate) struct IoGate {
    lane: OnceLock<Weak<Lane>>,
    drained: Condvar,
}

pub(super) struct Batch {
    gate: Arc<IoGate>,
    turn: Option<u64>,
    waiting: bool,
}

impl Core {
    // Called once before starting the workers. No strong cycle from the
    // driver's callback back into the runtime.
    pub(crate) fn bind_io(&self, gate: Arc<IoGate>) {
        debug_assert_eq!(self.lanes.len(), 1);
        let lane = &self.lanes[0];
        let _ = gate.lane.set(Arc::downgrade(lane));
        lock(&lane.queue).io = Some(Box::new(Batch {
            gate,
            turn: None,
            waiting: false,
        }));
    }
}

impl Batch {
    pub(super) fn ready(&self, depth: usize) {
        if depth >= MIN_READY {
            let _ = SOURCE.try_with(|source| source.set(Arc::as_ptr(&self.gate)));
        }
    }
}

impl Queue {
    pub(super) fn signal_driver(&self) {
        if let Some(batch) = &self.io
            && batch.waiting
        {
            batch.gate.drained.notify_one();
        }
    }
}

impl IoGate {
    pub(crate) fn before_park(&self) {
        // Only the driver thread consumes hints. An ordinary submission or
        // a wake from elsewhere cannot cause it to wait.
        if !std::ptr::eq(SOURCE.take(), self) {
            return;
        }
        let Some(lane) = self.lane.get().and_then(Weak::upgrade) else {
            return;
        };
        let Ok(mut q) = lane.queue.try_lock() else {
            return;
        };
        if q.closed || q.depth() < MIN_READY {
            return;
        }
        let turn = q.stats.polls;
        let batch = q.io.as_mut().unwrap();
        if batch.turn == Some(turn) {
            return;
        }
        batch.turn = Some(turn);
        batch.waiting = true;
        q.stats.io_waits += 1;
        // Release the queue while waiting. A blocked worker must not stop
        // timers: no retry on timeout, spurious wake or an unchanged turn.
        let (mut q, _) = self
            .drained
            .wait_timeout(q, WAIT)
            .unwrap_or_else(|e| e.into_inner());
        q.io.as_mut().unwrap().waiting = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runtime::Config;

    #[test]
    fn only_matching_driver_wakes_over_the_limit_can_request_one_wait_per_turn() {
        let core = Core::new(
            Config {
                threads: Default::default(),
                inbox_interval: 16,
                workers: 1,
                owners: 1,
                cpu_budget: 1,
                stall: Duration::from_millis(1),
                interval: Duration::from_millis(1),
                delay: Duration::from_millis(1),
                cooldown: Duration::from_millis(1),
                overload: 32,
                block_on_batching: true,
                peer_recovery: true,
                max_blocking: None,
            },
            None,
        );
        let gate = Arc::new(IoGate::default());
        let other = IoGate::default();
        core.bind_io(gate.clone());
        let lane = &core.lanes[0];
        let hint = || {
            let q = lock(&lane.queue);
            q.io.as_ref().unwrap().ready(q.depth());
        };
        for _ in 0..MIN_READY - 1 {
            assert!(core.submit(Some(0), async {}).is_ok());
        }
        hint();
        gate.before_park();
        assert_eq!(core.metrics().io_waits, 0);
        assert!(core.submit(Some(0), async {}).is_ok());
        // CPU submissions alone cannot request a driver wait.
        gate.before_park();
        hint();
        other.before_park();
        gate.before_park();
        assert_eq!(core.metrics().io_waits, 0);
        hint();
        gate.before_park();
        hint();
        gate.before_park();
        assert_eq!(core.metrics().io_waits, 1);
        lock(&lane.queue).stats.polls += 1;
        hint();
        gate.before_park();
        assert_eq!(core.metrics().io_waits, 2);
        core.close();
        assert_eq!(core.metrics().live, 0);
    }
}
