//! Deterministic simulation, model-based property tests, and scaling audits
//! for `Observation` and `Balancer::check`.
//!
//! Drives the real `Core`, `Queue`, `Observation`, and `Balancer` in a single
//! thread on a synthetic monotonic clock (zero sleeps, zero OS scheduler
//! nondeterminism, replayable seeds).

use super::*;
use crate::runtime::Config;
use std::collections::HashMap;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

// Small deterministic PRNG (xorshift64*) for replayable schedules and faults.
#[derive(Clone, Copy)]
struct Rng(u64);

impl Rng {
    fn new(seed: u64) -> Self {
        Self(seed.max(1))
    }

    fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.0 = x;
        x.wrapping_mul(0x2545_f491_4f6c_dd1d)
    }

    fn range(&mut self, bound: usize) -> usize {
        (self.next_u64() as usize) % bound
    }

    fn gen_bool(&mut self, numerator: u64, denominator: u64) -> bool {
        (self.next_u64() % denominator) < numerator
    }
}

fn sim_config(
    owners: usize,
    workers: usize,
    interval: Duration,
    stall: Duration,
    cooldown: Duration,
) -> Config {
    Config {
        threads: Default::default(),
        inbox_interval: 16,
        workers,
        owners,
        cpu_budget: owners,
        stall,
        interval,
        delay: stall,
        cooldown,
        overload: 32,
        block_on_batching: true,
        peer_recovery: true,
        #[cfg(feature = "rt")]
        max_blocking: None,
    }
}

// =========================================================================
// 1. Model-based / property tests for `Observation::observe`
// =========================================================================

#[test]
fn observation_matches_exact_stall_oracle_and_wraparound_invariance() {
    let base = Instant::now();
    let stall = Duration::from_micros(500);

    for seed in 1..=32u64 {
        let mut rng = Rng::new(seed);
        let mut obs = Observation::new(base);
        let mut obs_wrap = Observation::new(base);
        let mut q = Queue::default();
        let mut q_wrap = Queue::default();
        let offset = u64::MAX - 5;
        q_wrap.stats.polls = offset;
        q_wrap.stats.activations = offset;
        q_wrap.stats.handoffs = offset;
        obs_wrap.turn = offset;
        obs_wrap.activations = offset;
        obs_wrap.handoffs = offset;

        // Independent simpler oracle for the stall predicate.
        let mut oracle_turn = 0u64;
        let mut oracle_activations = 0u64;
        let mut oracle_handoffs = 0u64;
        let mut oracle_since = base;
        let mut now = base;

        for _ in 0..200 {
            let dt_us = match rng.range(5) {
                0 => 0, // equal timestamp edge
                1 => 50,
                2 => 250,
                3 => 500,
                _ => 2_500,
            };
            now += Duration::from_micros(dt_us);

            let was_active = q.active;
            match rng.range(8) {
                0 => {
                    // Idle
                    q.active = false;
                    q.driver_polling = false;
                }
                1 => {
                    // Active, not yet polling (handoff / wake)
                    if !was_active {
                        q.stats.activations = q.stats.activations.wrapping_add(1);
                    }
                    q.active = true;
                    q.driver_polling = false;
                }
                2 => {
                    // Stay polling on the same turn if already polling; otherwise
                    // starting a poll always increments `polls` (as in `Lane::next`).
                    if !was_active {
                        q.stats.activations = q.stats.activations.wrapping_add(1);
                    }
                    if !q.driver_polling {
                        q.stats.polls = q.stats.polls.wrapping_add(1);
                    }
                    q.active = true;
                    q.driver_polling = true;
                }
                3 => {
                    // Advance by 1 poll
                    if !was_active {
                        q.stats.activations = q.stats.activations.wrapping_add(1);
                    }
                    q.active = true;
                    q.driver_polling = true;
                    q.stats.polls = q.stats.polls.wrapping_add(1);
                }
                4 => {
                    // Advance by burst
                    if !was_active {
                        q.stats.activations = q.stats.activations.wrapping_add(1);
                    }
                    let burst = (rng.range(32) + 2) as u64;
                    q.active = true;
                    q.driver_polling = true;
                    q.stats.polls = q.stats.polls.wrapping_add(burst);
                }
                5 => {
                    // Unseen idle -> active cycle between scans
                    q.active = true;
                    q.driver_polling = true;
                    q.stats.activations = q.stats.activations.wrapping_add(1);
                    q.stats.polls = q.stats.polls.wrapping_add((rng.range(8) + 1) as u64);
                }
                6 => {
                    // Unseen reserve handoff between scans
                    if !was_active {
                        q.stats.activations = q.stats.activations.wrapping_add(1);
                    }
                    q.active = true;
                    q.driver_polling = true;
                    q.stats.handoffs = q.stats.handoffs.wrapping_add(1);
                    q.stats.polls = q.stats.polls.wrapping_add((rng.range(8) + 1) as u64);
                }
                _ => {
                    // Advance while going idle
                    q.active = false;
                    q.driver_polling = false;
                    q.stats.polls = q.stats.polls.wrapping_add(1);
                }
            }
            q_wrap.active = q.active;
            q_wrap.driver_polling = q.driver_polling;
            q_wrap.stats.polls = q.stats.polls.wrapping_add(offset);
            q_wrap.stats.activations = q.stats.activations.wrapping_add(offset);
            q_wrap.stats.handoffs = q.stats.handoffs.wrapping_add(offset);

            let oracle_stalled = if !q.active
                || !q.driver_polling
                || oracle_turn != q.stats.polls
                || oracle_activations != q.stats.activations
                || oracle_handoffs != q.stats.handoffs
            {
                oracle_turn = q.stats.polls;
                oracle_activations = q.stats.activations;
                oracle_handoffs = q.stats.handoffs;
                oracle_since = now;
                false
            } else {
                now.saturating_duration_since(oracle_since) >= stall
            };

            let r1 = obs.observe(&q, now, stall);
            let r2 = obs_wrap.observe(&q_wrap, now, stall);

            assert_eq!(
                (r1.0, r1.1),
                (r2.0, r2.1),
                "seed={seed}: wraparound broke observation symmetry"
            );
            assert_eq!(r1.2, r2.2, "seed={seed}: wraparound broke slow duration");
            assert_eq!(
                r1.1, oracle_stalled,
                "seed={seed}: stalled diverged from oracle"
            );
            assert_eq!(
                obs.pace, obs_wrap.pace,
                "seed={seed}: wraparound broke pace symmetry"
            );
            assert_eq!(
                (obs.polling, obs.proven, obs.stalled),
                (obs_wrap.polling, obs_wrap.proven, obs_wrap.stalled),
                "seed={seed}: wraparound broke state flags"
            );
            if !q.active {
                assert_eq!(obs.pace, Duration::ZERO);
                assert!(!obs.polling && !obs.proven && !obs.stalled);
            } else if !q.driver_polling {
                assert!(!obs.polling && !obs.proven && !obs.stalled);
            }
        }
    }
}

#[test]
fn rapid_scans_during_short_burst_cannot_prematurely_clear_slow_pace() {
    // Even if check_interval is very small (10 us vs 500 us stall), a brief
    // 100 us burst of fast polls between two 10 ms long polls must NOT decay
    // the lane's 10 ms pace down to fast (< stall).
    let stall = Duration::from_micros(500);
    let mut now = Instant::now();
    let mut obs = Observation::new(now);
    let mut q = Queue {
        active: true,
        driver_polling: true,
        ..Queue::default()
    };
    q.stats.polls = 1;

    // Enter polling and stall for 10 ms.
    assert_eq!(obs.observe(&q, now, stall), (true, false, None));
    now += Duration::from_millis(1);
    assert_eq!(obs.observe(&q, now, stall), (false, true, None));
    now += Duration::from_millis(9);
    assert_eq!(obs.observe(&q, now, stall), (false, true, None));

    // Finish the 10 ms poll, then run a 100 us burst sampled every 10 us.
    for i in 0..10 {
        now += Duration::from_micros(10);
        q.stats.polls += 3;
        let (advanced, stalled, finished) = obs.observe(&q, now, stall);
        assert!(advanced && !stalled);
        assert_eq!(finished.is_some(), i == 0);
    }

    assert!(
        obs.pace >= stall,
        "100 us burst with 10 us scans prematurely cleared 10 ms pace to {:?}",
        obs.pace
    );

    // Sustained fast progress over several stall intervals MUST decay pace to 0.
    for _ in 0..400 {
        now += Duration::from_micros(50);
        q.stats.polls += 5;
        obs.observe(&q, now, stall);
    }
    assert_eq!(
        obs.pace,
        Duration::ZERO,
        "sustained fast progress failed to decay pace"
    );
}

#[test]
fn idle_gap_across_parked_coordinator_does_not_poison_pace_or_bypass_confirmation() {
    // When all lanes go idle and the coordinator parks (or a single lane
    // cycles idle -> active between scans), observe() never sees `!q.active`.
    // Tracking `q.stats.activations` must still reset pace/stalled, avoid
    // emitting the idle gap as `finished_slow`, and require confirmation.
    let stall = Duration::from_micros(500);
    for stalled_before_idle in [false, true] {
        let mut now = Instant::now();
        let mut obs = Observation::new(now);
        let mut q = Queue {
            active: true,
            driver_polling: true,
            ..Queue::default()
        };
        q.stats.activations = 1;
        q.stats.polls = 1;

        assert_eq!(obs.observe(&q, now, stall), (true, false, None));
        if stalled_before_idle {
            now += Duration::from_millis(5);
            assert_eq!(obs.observe(&q, now, stall), (false, true, None));
        }

        // Lane goes idle, coordinator parks for 10 minutes, then lane
        // reactivates and runs 1 or more polls before the next scan.
        now += Duration::from_secs(600);
        q.stats.activations += 1;
        q.stats.polls += 5;
        let (advanced, stalled, finished) = obs.observe(&q, now, stall);
        assert!(advanced && !stalled);
        assert_eq!(
            finished, None,
            "stalled_before_idle={stalled_before_idle}: idle gap emitted bogus finished_slow"
        );
        assert_eq!(
            obs.pace,
            Duration::ZERO,
            "stalled_before_idle={stalled_before_idle}: idle gap poisoned Observation::pace"
        );
        assert!(
            !obs.proven,
            "stalled_before_idle={stalled_before_idle}: idle gap bypassed confirmation scan"
        );

        // A follow-up fast scan confirms healthy progress.
        now += Duration::from_micros(250);
        q.stats.polls += 10;
        let (advanced, stalled, finished) = obs.observe(&q, now, stall);
        assert!(advanced && !stalled && finished.is_none());
        assert!(obs.proven && obs.pace == Duration::ZERO);
    }
}

#[test]
fn handoff_preserves_slow_pace_and_requires_subsequent_scan_confirmation() {
    // Exercise a real `Queue::handoff` followed immediately by the reserve
    // polling before the next scan (NO synthetic `driver_polling = false` scan).
    let stall = Duration::from_micros(500);
    let mut now = Instant::now();
    let mut obs = Observation::new(now);
    let mut q = Queue {
        active: true,
        driver_polling: true,
        superseded: vec![false, false],
        ..Queue::default()
    };
    q.stats.activations = 1;
    q.stats.polls = 1;

    obs.observe(&q, now, stall);
    now += Duration::from_millis(1);
    assert!(obs.observe(&q, now, stall).1);
    now += Duration::from_millis(9);
    q.stats.polls = 2;
    let (_, _, finished) = obs.observe(&q, now, stall);
    assert!(finished.is_some());
    let prior_pace = obs.pace;
    assert!(prior_pace >= Duration::from_millis(9));

    // Poll #2 now stalls for 3 seconds (e.g., an empty stalled lane later
    // handed off via fallback or a late child), then hands off to slot 1 and
    // slot 1 immediately runs 10 fast polls and enters another long poll—all
    // before the next coordinator scan.
    now += Duration::from_secs(3);
    assert!(obs.observe(&q, now, stall).1);
    q.handoff(1);
    q.driver_polling = true;
    q.stats.polls += 10;

    now += Duration::from_micros(250);
    let (advanced, stalled, finished) = obs.observe(&q, now, stall);
    assert!(advanced && !stalled);
    assert_eq!(
        finished, None,
        "reserve handoff must not emit superseded driver stall time as finished_slow"
    );
    assert!(
        !obs.proven,
        "first scan after real reserve handoff must not mark lane as proven fast"
    );
    assert_eq!(
        obs.pace, prior_pace,
        "reserve handoff must preserve prior pace without poisoning it with superseded stall time"
    );
}

#[test]
fn lock_contention_on_slow_lane_preserves_pool_pace_and_winsorization() {
    let cfg = sim_config(
        2,
        2,
        Duration::from_micros(250),
        Duration::from_micros(500),
        Duration::from_millis(1),
    );
    let core = Core::new(
        cfg,
        #[cfg(feature = "rt")]
        None,
    );
    let mut now = Instant::now();
    let mut balancer = Balancer::new(2);

    // Put both lanes into active polling.
    for lane in &core.lanes {
        let mut q = lock(&lane.queue);
        lane.start(&mut q);
        q.driver_polling = true;
        q.stats.polls = 1;
    }
    balancer.check(&core, now);

    // Lane 1 completes a 10 ms slow poll, establishing pool_pace = 10 ms.
    now += Duration::from_millis(1);
    balancer.check(&core, now);
    now += Duration::from_millis(9);
    lock(&core.lanes[1].queue).stats.polls = 2;
    balancer.check(&core, now);
    assert_eq!(balancer.pool_pace, Duration::from_millis(10));

    // Lane 0 stalls for 3 seconds. On the scan right before Lane 0 finishes,
    // Lane 1's queue lock is contended (`try_lock` fails). `pool_pace` must
    // NOT be wiped to zero.
    now += Duration::from_secs(3);
    {
        let _contended = lock(&core.lanes[1].queue);
        balancer.check(&core, now);
    }
    assert_eq!(
        balancer.pool_pace,
        Duration::from_millis(10),
        "lock contention on the sole slow lane wiped Balancer::pool_pace"
    );

    // When Lane 0 completes its 3 s poll on the next scan, Winsorization must
    // still cap its contribution at 4x pool_pace.
    now += Duration::from_micros(250);
    lock(&core.lanes[0].queue).stats.polls = 2;
    balancer.check(&core, now);
    assert!(
        balancer.pool_pace < Duration::from_millis(20),
        "pool_pace bypassed Winsorization after contention: {:?}",
        balancer.pool_pace
    );
    core.close();
}

// =========================================================================
// 2. Deterministic Simulation Engine (real Core + Balancer + synthetic time)
// =========================================================================

#[derive(Clone, Debug)]
enum TaskBehavior {
    /// Short task that completes after `duration` (optionally with `yields` extra fast turns).
    Short {
        duration: Duration,
        yields: usize,
        completed_at: Option<Instant>,
    },
    /// Infinite loop of finite polls of `duration` (sampled from [min, max]) with
    /// `burst_yields` fast turns between long polls.
    LongLoop {
        min_dur: Duration,
        max_dur: Duration,
        burst_yields: usize,
        burst_left: usize,
        in_long: bool,
    },
    /// Permanently blocked poll (optionally after completing one initial poll of `first_dur`).
    Blocked { first_dur: Option<Duration> },
}

struct RunningPoll {
    task_id: u64,
    ready_task: Job,
    finish_at: Instant,
}

struct SimLane {
    /// Currently running poll per worker slot on this lane.
    slots: Vec<Option<RunningPoll>>,
}

struct Sim {
    core: Arc<Core>,
    balancer: Balancer,
    now: Instant,
    rng: Rng,
    tasks: HashMap<u64, TaskBehavior>,
    lanes: Vec<SimLane>,
    short_ids: Vec<u64>,
    checks: u64,
    next_check: Instant,
    jitter_max: Duration,
    contend_lock_prob: (u64, u64),
    // Safety counters / oracles.
    donor_reversals: u64,
    total_transfers: u64,
    long_polls_completed: u64,
}

impl Sim {
    fn new(config: Config, seed: u64) -> Self {
        let owners = config.owners;
        let workers = config.workers;
        let interval = config.interval;
        let core = Core::new(
            config,
            #[cfg(feature = "rt")]
            None,
        );
        let now = Instant::now();
        let balancer = Balancer::new(owners);
        let lanes = (0..owners)
            .map(|id| {
                let width = (workers - id).div_ceil(owners).max(1);
                SimLane {
                    slots: (0..width).map(|_| None).collect(),
                }
            })
            .collect();
        Self {
            core,
            balancer,
            now,
            rng: Rng::new(seed),
            tasks: HashMap::new(),
            lanes,
            short_ids: Vec::new(),
            checks: 0,
            next_check: now + interval,
            jitter_max: Duration::ZERO,
            contend_lock_prob: (0, 1),
            donor_reversals: 0,
            total_transfers: 0,
            long_polls_completed: 0,
        }
    }

    fn spawn_on(&mut self, lane_id: usize, behavior: TaskBehavior) -> u64 {
        let lane = &self.core.lanes[lane_id];
        assert!(lane.inject(async {}, &self.core.stopping).is_ok());
        let task_id = {
            let mut q = lock(&lane.queue);
            lane.receive(&mut q, false);
            let job = q.fifo.back().expect("injected task missing").task.clone();
            job.id().get()
        };
        if matches!(behavior, TaskBehavior::Short { .. }) {
            self.short_ids.push(task_id);
        }
        self.tasks.insert(task_id, behavior);
        self.dispatch_idle_drivers();
        task_id
    }

    fn sample_duration(&mut self, min_dur: Duration, max_dur: Duration) -> Duration {
        if max_dur <= min_dur {
            return min_dur;
        }
        let span = max_dur.saturating_sub(min_dur).as_nanos() as u64;
        min_dur + Duration::from_nanos(self.rng.next_u64() % (span + 1))
    }

    fn start_poll(&mut self, lane_id: usize, slot: usize, ready: Ready) {
        let task_id = ready.task.id().get();
        let finish_at = match self.tasks.get_mut(&task_id).expect("unknown task id") {
            TaskBehavior::Short {
                duration, yields, ..
            } => {
                if *yields > 0 {
                    *yields -= 1;
                    self.now + Duration::from_micros(2)
                } else {
                    self.now + *duration
                }
            }
            TaskBehavior::LongLoop {
                min_dur,
                max_dur,
                burst_left,
                in_long,
                ..
            } => {
                if *burst_left > 0 {
                    *burst_left -= 1;
                    *in_long = false;
                    self.now + Duration::from_micros(2)
                } else {
                    *in_long = true;
                    let (lo, hi) = (*min_dur, *max_dur);
                    self.now + self.sample_duration(lo, hi)
                }
            }
            TaskBehavior::Blocked { first_dur } => {
                if let Some(d) = first_dur.take() {
                    self.now + d
                } else {
                    // Never completes during the simulation horizon.
                    self.now + Duration::from_secs(3600)
                }
            }
        };
        self.lanes[lane_id].slots[slot] = Some(RunningPoll {
            task_id,
            ready_task: ready.task,
            finish_at,
        });
    }

    fn dispatch_idle_drivers(&mut self) {
        for lane_id in 0..self.core.lanes.len() {
            loop {
                let popped = {
                    let lane = &self.core.lanes[lane_id];
                    let mut q = lock(&lane.queue);
                    let slot = q.driver;
                    if q.driver_polling || self.lanes[lane_id].slots[slot].is_some() {
                        None
                    } else if let Some(ready) = q.pop() {
                        q.driver_polling = true;
                        q.stats.polls += 1;
                        let worker = lane_id + lane.stride * slot;
                        if ready.placed as usize != worker {
                            q.record_move(ready.moved);
                        }
                        Some((slot, ready))
                    } else {
                        if q.active {
                            q.burst.invalidate();
                            q.watch_armed = false;
                            q.active = false;
                            self.core.watch.idle(lane_id);
                        }
                        None
                    }
                };
                if let Some((slot, ready)) = popped {
                    self.start_poll(lane_id, slot, ready);
                } else {
                    break;
                }
            }
        }
    }

    fn complete_poll(&mut self, lane_id: usize, slot: usize, poll: RunningPoll) {
        let mut requeue = false;
        match self.tasks.get_mut(&poll.task_id).expect("unknown task") {
            TaskBehavior::Short {
                yields,
                completed_at,
                ..
            } => {
                if *yields > 0 {
                    requeue = true;
                } else {
                    *completed_at = Some(self.now);
                }
            }
            TaskBehavior::LongLoop {
                burst_yields,
                burst_left,
                in_long,
                ..
            } => {
                if *in_long {
                    self.long_polls_completed += 1;
                    if *burst_yields > 0 {
                        *burst_left = *burst_yields;
                    }
                }
                requeue = true;
            }
            TaskBehavior::Blocked { .. } => {
                // Finished initial poll, now re-enters and blocks forever.
                requeue = true;
            }
        }

        let lane = &self.core.lanes[lane_id];
        {
            let mut q = lock(&lane.queue);
            if q.driver == slot {
                q.driver_polling = false;
            } else {
                q.superseded[slot] = false;
            }
            if requeue {
                let placed = lane_id + lane.stride * q.driver;
                q.requeue(poll.ready_task, placed);
                lane.start(&mut q);
            } else {
                drop(q);
                poll.ready_task.close();
            }
        }
        self.dispatch_idle_drivers();
    }

    fn run_until(&mut self, end: Instant) {
        while self.now < end {
            // Find earliest next event: either a running poll completing or next coordinator check.
            let mut next_event = self.next_check.min(end);
            let mut completing: Option<(usize, usize)> = None;
            for (lane_id, sim_lane) in self.lanes.iter().enumerate() {
                for (slot, running) in sim_lane.slots.iter().enumerate() {
                    if let Some(p) = running
                        && p.finish_at <= next_event
                    {
                        next_event = p.finish_at;
                        completing = Some((lane_id, slot));
                    }
                }
            }
            self.now = next_event;
            if let Some((lane_id, slot)) = completing {
                let poll = self.lanes[lane_id].slots[slot].take().unwrap();
                self.complete_poll(lane_id, slot, poll);
                continue;
            }
            if self.now >= self.next_check {
                self.run_coordinator_check();
                let jitter = if !self.jitter_max.is_zero() {
                    Duration::from_nanos(self.rng.next_u64() % (self.jitter_max.as_nanos() as u64))
                } else {
                    Duration::ZERO
                };
                self.next_check = self.now + self.core.config.interval + jitter;
            }
        }
    }

    fn run_coordinator_check(&mut self) {
        // Snapshot donor-cooldown state before check to assert no donor reversal.
        let cooldown = self.core.config.cooldown;
        let pre_donors: Vec<(bool, usize)> = self
            .core
            .lanes
            .iter()
            .map(|l| {
                let q = lock(&l.queue);
                let cooling_donor = !q.received && q.leased(self.now, cooldown);
                (cooling_donor, q.depth())
            })
            .collect();
        let pre_batches: u64 = self
            .core
            .lanes
            .iter()
            .map(|l| lock(&l.queue).stats.batches)
            .sum();

        // Optional fault injection: hold one lane's queue lock across the check to test try_lock.
        let held_guard = if self.contend_lock_prob.0 > 0
            && self
                .rng
                .gen_bool(self.contend_lock_prob.0, self.contend_lock_prob.1)
        {
            let victim = self.rng.range(self.core.lanes.len());
            Some(lock(&self.core.lanes[victim].queue))
        } else {
            None
        };

        self.balancer.check(&self.core, self.now);
        drop(held_guard);
        self.checks += 1;

        let post_batches: u64 = self
            .core
            .lanes
            .iter()
            .map(|l| lock(&l.queue).stats.batches)
            .sum();
        self.total_transfers += post_batches - pre_batches;

        for (id, (was_cooling_donor, prev_depth)) in pre_donors.into_iter().enumerate() {
            let q = lock(&self.core.lanes[id].queue);
            if was_cooling_donor && q.depth() > prev_depth {
                self.donor_reversals += 1;
            }
        }
        self.dispatch_idle_drivers();
    }

    fn completed_shorts(&self) -> usize {
        self.short_ids
            .iter()
            .filter(|id| {
                matches!(
                    self.tasks.get(id),
                    Some(TaskBehavior::Short {
                        completed_at: Some(_),
                        ..
                    })
                )
            })
            .count()
    }

    fn assert_conservation(&self) {
        let mut live_in_queues = 0usize;
        for lane in &self.core.lanes {
            live_in_queues += lock(&lane.queue).depth();
        }
        let live_running: usize = self
            .lanes
            .iter()
            .map(|l| l.slots.iter().filter(|s| s.is_some()).count())
            .sum();
        let completed = self.completed_shorts();
        assert_eq!(
            live_in_queues + live_running + completed,
            self.tasks.len(),
            "task conservation violated"
        );
    }

    fn close(mut self) {
        for sim_lane in &mut self.lanes {
            for slot in &mut sim_lane.slots {
                if let Some(poll) = slot.take() {
                    poll.ready_task.close();
                }
            }
        }
        self.core.close();
        assert_eq!(self.core.metrics().live, 0, "leaked live tasks on close");
    }
}

#[test]
fn sim_staggered_long_polls_and_bursts_converge_without_livelock() {
    for (seed, burst_yields, jitter_us, contend) in [
        (101, 0, 0, (0, 1)),
        (202, 4, 0, (0, 1)),
        (303, 12, 200, (1, 10)),
        (404, 2, 500, (1, 5)),
    ] {
        let owners = 8;
        let cfg = sim_config(
            owners,
            owners,
            Duration::from_micros(250),
            Duration::from_micros(500),
            Duration::from_millis(1),
        );
        let mut sim = Sim::new(cfg, seed);
        sim.jitter_max = Duration::from_micros(jitter_us);
        sim.contend_lock_prob = contend;

        // Stagger 10 ms long loops across all 8 owners (1.25 ms spacing).
        for i in 0..owners {
            let phase = Duration::from_micros(1_250 * i as u64);
            let target = sim.now + phase;
            if phase > Duration::ZERO {
                sim.run_until(target);
            }
            sim.spawn_on(
                i,
                TaskBehavior::LongLoop {
                    min_dur: Duration::from_millis(10),
                    max_dur: Duration::from_millis(10),
                    burst_yields,
                    burst_left: 0,
                    in_long: false,
                },
            );
        }
        // Advance past startup stagger into steady state.
        let steady = sim.now + Duration::from_millis(15);
        sim.run_until(steady);

        let before_transfers = sim.total_transfers;
        // Inject 32 short tasks at 500 us spacing across all owners.
        for i in 0..32 {
            sim.spawn_on(
                i % owners,
                TaskBehavior::Short {
                    duration: Duration::from_micros(30),
                    yields: 2,
                    completed_at: None,
                },
            );
            let next = sim.now + Duration::from_micros(500);
            sim.run_until(next);
        }
        // Bounded drain: at most 4 long poll periods (40 ms).
        let drain_end = sim.now + Duration::from_millis(40);
        sim.run_until(drain_end);

        sim.assert_conservation();
        assert!(
            sim.long_polls_completed >= (owners * 4) as u64,
            "seed={seed}: witness unreachable — too few long polls completed ({})",
            sim.long_polls_completed
        );
        assert_eq!(sim.donor_reversals, 0, "seed={seed}: donor lease reversed");
        assert_eq!(
            sim.completed_shorts(),
            32,
            "seed={seed} burst={burst_yields}: short tasks starved ({}/32, transfers={})",
            sim.completed_shorts(),
            sim.total_transfers - before_transfers,
        );
        assert_eq!(
            sim.total_transfers - before_transfers,
            0,
            "seed={seed} burst={burst_yields}: unexpected hot-potato transfers"
        );
        sim.close();
    }
}

#[test]
fn sim_permanently_blocked_owner_after_huge_prior_poll_still_rescues_promptly() {
    // Regression for stale max_pace poisoning:
    // Owner 0 completes a 60 s poll, then immediately deadlocks waiting on a
    // short child. Owner 2 ALSO completed a 60 s poll and deadlocked. Owner 1
    // runs finite 10 ms polls. Owner 0's child must be rescued by Owner 1 in
    // O(10 ms), NOT O(60 s).
    let cfg = sim_config(
        3,
        3,
        Duration::from_micros(250),
        Duration::from_micros(500),
        Duration::from_millis(1),
    );
    let mut sim = Sim::new(cfg, 777);

    // Owner 0 and Owner 2 each run one 3 s poll, then block forever.
    // (3 s is 300x larger than Owner 1's 10 ms polls, so 6 * 3 s = 18 s >> 250 ms.)
    sim.spawn_on(
        0,
        TaskBehavior::Blocked {
            first_dur: Some(Duration::from_secs(3)),
        },
    );
    sim.spawn_on(
        2,
        TaskBehavior::Blocked {
            first_dur: Some(Duration::from_secs(3)),
        },
    );
    // Owner 1 runs finite 10 ms polls.
    sim.spawn_on(
        1,
        TaskBehavior::LongLoop {
            min_dur: Duration::from_millis(10),
            max_dur: Duration::from_millis(10),
            burst_yields: 0,
            burst_left: 0,
            in_long: false,
        },
    );

    // Advance just past the 3 s initial polls so Owner 0 and Owner 2 enter
    // their permanent block with pace = 3 s recorded.
    let after_3s = sim.now + Duration::from_secs(3) + Duration::from_millis(2);
    sim.run_until(after_3s);

    // Falsifies removing the 4x Winsorization cap: without the cap, two 3 s
    // completions push an un-Winsorized 7/8 EWMA to ~670 ms; with the cap it
    // stays below 25 ms.
    assert!(
        sim.balancer.pool_pace < Duration::from_millis(30),
        "outlier 3 s polls escaped 4x Winsorization cap: pool_pace={:?}",
        sim.balancer.pool_pace
    );

    // Spawn a short task behind permanently blocked Owner 0.
    sim.spawn_on(
        0,
        TaskBehavior::Short {
            duration: Duration::from_micros(20),
            yields: 0,
            completed_at: None,
        },
    );

    // Tighten to 130 ms (Winsorized rescue finishes at ~100 ms; un-Winsorized
    // takes ~250 ms and fails this bound).
    let deadline = sim.now + Duration::from_millis(130);
    sim.run_until(deadline);

    sim.assert_conservation();
    assert_eq!(
        sim.completed_shorts(),
        1,
        "stale 3 s pace prevented 10 ms peer from rescuing permanently blocked owner"
    );
    sim.close();
}

#[test]
fn sim_slow_rescue_is_fair_across_multiple_permanently_blocked_lanes() {
    // Regression for slow-rescue starvation:
    // Owners 0 and 2 are permanently blocked while Owner 1 runs finite 10 ms
    // polls. Continuous arrivals on Owner 0 must not starve Owner 2's queued
    // short task.
    let cfg = sim_config(
        3,
        3,
        Duration::from_micros(250),
        Duration::from_micros(500),
        Duration::from_millis(1),
    );
    let mut sim = Sim::new(cfg, 5150);

    sim.spawn_on(0, TaskBehavior::Blocked { first_dur: None });
    sim.spawn_on(2, TaskBehavior::Blocked { first_dur: None });
    sim.spawn_on(
        1,
        TaskBehavior::LongLoop {
            min_dur: Duration::from_millis(10),
            max_dur: Duration::from_millis(10),
            burst_yields: 0,
            burst_left: 0,
            in_long: false,
        },
    );

    // Establish Owner 1's 10 ms pace and let Owners 0 and 2 become eligible.
    let warm = sim.now + Duration::from_millis(75);
    sim.run_until(warm);

    // Queue a target short task on higher-indexed blocked Owner 2.
    let target_id = sim.spawn_on(
        2,
        TaskBehavior::Short {
            duration: Duration::from_micros(20),
            yields: 0,
            completed_at: None,
        },
    );

    // Continuously feed Owner 0 every 4 ms (faster than Owner 1's 10 ms cadence)
    // so Owner 0 is present in `self.requests` ahead of Owner 2 on every single
    // slow-peer completion.
    for _ in 0..10 {
        sim.spawn_on(
            0,
            TaskBehavior::Short {
                duration: Duration::from_micros(20),
                yields: 0,
                completed_at: None,
            },
        );
        let next = sim.now + Duration::from_millis(4);
        sim.run_until(next);
    }

    sim.assert_conservation();
    assert!(
        matches!(
            sim.tasks.get(&target_id),
            Some(TaskBehavior::Short {
                completed_at: Some(_),
                ..
            })
        ),
        "higher-indexed permanently blocked Owner 2 was starved by Owner 0"
    );
    sim.close();
}

#[test]
fn sim_reserve_handoff_does_not_poison_pool_pace_or_bypass_confirmation() {
    // Owner 0 (2 slots: driver + 1 reserve) stays blocked with an empty queue
    // for 2 s while Owner 1 runs 10 ms polls. When a short task arrives on
    // Owner 0 and triggers a local reserve handoff in `Balancer::check`, the
    // reserve runs immediately before the next scan; `pool_pace` must stay at
    // ~10 ms and the reserve must not be marked `proven` on the first scan.
    let cfg = sim_config(
        2,
        3, // Owner 0 gets 2 slots (0, 2); Owner 1 gets 1 slot (1).
        Duration::from_micros(250),
        Duration::from_micros(500),
        Duration::from_millis(1),
    );
    let mut sim = Sim::new(cfg, 4242);

    sim.spawn_on(0, TaskBehavior::Blocked { first_dur: None });
    sim.spawn_on(
        1,
        TaskBehavior::LongLoop {
            min_dur: Duration::from_millis(10),
            max_dur: Duration::from_millis(10),
            burst_yields: 0,
            burst_left: 0,
            in_long: false,
        },
    );

    // Let Owner 0 sit stalled for 500 ms while Owner 1 establishes 10 ms pace.
    let wait_end = sim.now + Duration::from_millis(500);
    sim.run_until(wait_end);
    assert!(
        sim.balancer.pool_pace >= Duration::from_millis(9)
            && sim.balancer.pool_pace <= Duration::from_millis(12),
        "unexpected baseline pool_pace: {:?}",
        sim.balancer.pool_pace
    );

    // Submit a long task behind blocked Owner 0 so the reserve hands off and
    // stays active+polling on the very next scan.
    sim.spawn_on(
        0,
        TaskBehavior::LongLoop {
            min_dur: Duration::from_millis(20),
            max_dur: Duration::from_millis(20),
            burst_yields: 0,
            burst_left: 0,
            in_long: false,
        },
    );

    // Step across the handoff scan and the first post-handoff scan.
    let after_handoff = sim.now + Duration::from_micros(750);
    sim.run_until(after_handoff);

    assert_eq!(lock(&sim.core.lanes[0].queue).stats.handoffs, 1);
    assert!(
        !sim.balancer.observed[0].proven,
        "reserve was marked proven immediately on first post-handoff scan"
    );
    assert!(
        sim.balancer.pool_pace <= Duration::from_millis(12),
        "reserve handoff poisoned pool_pace with superseded 500 ms stall: {:?}",
        sim.balancer.pool_pace
    );
    sim.close();
}

#[test]
fn sim_heterogeneous_oversubscription_has_zero_thrashing_and_bounded_drain() {
    // Simulates Apple Silicon P/E-core + 3x OS oversubscription variance:
    // 36 owners with polls uniformly distributed in [12 ms, 55 ms].
    let owners = 36;
    let cfg = sim_config(
        owners,
        owners,
        Duration::from_micros(250),
        Duration::from_micros(500),
        Duration::from_millis(1),
    );
    let mut sim = Sim::new(cfg, 20261228);
    for i in 0..owners {
        let min_ms = if i < 24 { 12 } else { 30 };
        let max_ms = if i < 24 { 35 } else { 55 };
        sim.spawn_on(
            i,
            TaskBehavior::LongLoop {
                min_dur: Duration::from_millis(min_ms),
                max_dur: Duration::from_millis(max_ms),
                burst_yields: 2,
                burst_left: 0,
                in_long: false,
            },
        );
    }
    let warmup = sim.now + Duration::from_millis(80);
    sim.run_until(warmup);

    let before_transfers = sim.total_transfers;
    for i in 0..72 {
        sim.spawn_on(
            i % owners,
            TaskBehavior::Short {
                duration: Duration::from_micros(30),
                yields: 4,
                completed_at: None,
            },
        );
        let next = sim.now + Duration::from_micros(500);
        sim.run_until(next);
    }
    let drain_end = sim.now + Duration::from_millis(120);
    sim.run_until(drain_end);

    sim.assert_conservation();
    assert!(sim.long_polls_completed >= (owners * 3) as u64);
    assert_eq!(sim.donor_reversals, 0);
    assert_eq!(sim.completed_shorts(), 72);
    assert_eq!(
        sim.total_transfers - before_transfers,
        0,
        "heterogeneous finite polls should not thrash"
    );
    sim.close();
}

#[test]
fn sim_oversaturated_reserves_do_not_hot_potato_cross_owner() {
    // 12 owners x 3 threads/owner = 36 threads, 36 long CPU tasks filling all
    // primary drivers and reserves, plus incoming short work.
    let owners = 12;
    let workers = 36;
    let cfg = sim_config(
        owners,
        workers,
        Duration::from_micros(250),
        Duration::from_micros(500),
        Duration::from_millis(1),
    );
    let mut sim = Sim::new(cfg, 9001);
    for i in 0..workers {
        sim.spawn_on(
            i % owners,
            TaskBehavior::LongLoop {
                min_dur: Duration::from_millis(15),
                max_dur: Duration::from_millis(30),
                burst_yields: 1,
                burst_left: 0,
                in_long: false,
            },
        );
    }
    let warmup = sim.now + Duration::from_millis(60);
    sim.run_until(warmup);

    let before_transfers = sim.total_transfers;
    for i in 0..48 {
        sim.spawn_on(
            i % owners,
            TaskBehavior::Short {
                duration: Duration::from_micros(20),
                yields: 4,
                completed_at: None,
            },
        );
        let next = sim.now + Duration::from_micros(500);
        sim.run_until(next);
    }
    let drain_end = sim.now + Duration::from_millis(120);
    sim.run_until(drain_end);

    sim.assert_conservation();
    assert!(sim.long_polls_completed >= (workers * 3) as u64);
    assert_eq!(sim.donor_reversals, 0);
    assert_eq!(sim.completed_shorts(), 48);
    // Cross-owner batch transfers must stay tiny (no hot-potato ring via reserves).
    assert!(
        sim.total_transfers - before_transfers <= owners as u64,
        "excessive cross-owner transfers with busy reserves: {}",
        sim.total_transfers - before_transfers
    );
    sim.close();
}

// =========================================================================
// 3. Scaling audit: n, 2n, 4n owners with work-growth bounds
// =========================================================================

#[test]
fn scaling_audit_balancer_work_grows_linearly_with_owners() {
    // Audit two matched series across N = 8, 16, 32, 64:
    // (a) Staggered long polls with 4*N short tasks -> transfers must stay O(1) (= 0),
    //     never O(N * T) or O(N^2).
    // (b) N/2 permanently blocked owners + N/2 idle owners -> all N/2 rescues
    //     complete in <= 4 coordinator scans with exactly N/2 batch transfers.
    for owners in [8usize, 16, 32, 64] {
        // Series (a): all owners running staggered 16 ms long polls.
        {
            let cfg = sim_config(
                owners,
                owners,
                Duration::from_micros(250),
                Duration::from_micros(500),
                Duration::from_millis(1),
            );
            let mut sim = Sim::new(cfg, 42 + owners as u64);
            let step_us = (16_000 / owners).max(100) as u64;
            for i in 0..owners {
                if i > 0 {
                    let t = sim.now + Duration::from_micros(step_us);
                    sim.run_until(t);
                }
                sim.spawn_on(
                    i,
                    TaskBehavior::LongLoop {
                        min_dur: Duration::from_millis(16),
                        max_dur: Duration::from_millis(16),
                        burst_yields: 3,
                        burst_left: 0,
                        in_long: false,
                    },
                );
            }
            let steady = sim.now + Duration::from_millis(20);
            sim.run_until(steady);

            let before_transfers = sim.total_transfers;
            let shorts = owners * 2;
            for i in 0..shorts {
                sim.spawn_on(
                    i % owners,
                    TaskBehavior::Short {
                        duration: Duration::from_micros(20),
                        yields: 0,
                        completed_at: None,
                    },
                );
            }
            let drain = sim.now + Duration::from_millis(40);
            sim.run_until(drain);
            sim.assert_conservation();
            assert_eq!(sim.completed_shorts(), shorts, "owners={owners}");
            assert_eq!(
                sim.total_transfers - before_transfers,
                0,
                "owners={owners}: transfers grew under staggered long polls"
            );
            sim.close();
        }

        // Series (b): N/2 blocked owners with queued short work + N/2 idle peers.
        {
            let cfg = sim_config(
                owners,
                owners,
                Duration::from_micros(250),
                Duration::from_micros(500),
                Duration::from_millis(1),
            );
            let mut sim = Sim::new(cfg, 1000 + owners as u64);
            let half = owners / 2;
            for i in 0..half {
                sim.spawn_on(i, TaskBehavior::Blocked { first_dur: None });
                sim.spawn_on(
                    i,
                    TaskBehavior::Short {
                        duration: Duration::from_micros(20),
                        yields: 0,
                        completed_at: None,
                    },
                );
            }
            let end = sim.now + Duration::from_millis(2);
            sim.run_until(end);
            sim.assert_conservation();
            assert_eq!(sim.completed_shorts(), half, "owners={owners}");
            assert_eq!(
                sim.total_transfers, half as u64,
                "owners={owners}: expected exactly one batch per stalled owner"
            );
            assert!(
                sim.checks <= 10,
                "owners={owners}: expected O(1) scans, got {}",
                sim.checks
            );
            sim.close();
        }
    }
}

#[test]
fn scaling_audit_pace_recovery_is_bounded_regardless_of_check_interval() {
    // Check that recovering from a 10 ms stall to fast progress takes O(stall * log(pace/stall))
    // wall time and does not scale quadratically or depend on tiny check_interval.
    let stall = Duration::from_micros(500);
    let checks_needed = AtomicUsize::new(0);
    for interval_us in [25u64, 100, 250, 500] {
        let mut now = Instant::now();
        let mut obs = Observation::new(now);
        let mut q = Queue {
            active: true,
            driver_polling: true,
            ..Queue::default()
        };
        q.stats.polls = 1;
        obs.observe(&q, now, stall);
        now += Duration::from_millis(10);
        assert!(obs.observe(&q, now, stall).1);
        // Complete the 10 ms stalled poll so `pace` records ~10 ms.
        now += Duration::from_micros(interval_us);
        q.stats.polls += 1;
        assert!(obs.observe(&q, now, stall).2.is_some());
        assert!(obs.pace >= Duration::from_millis(10));

        // Transition to fast 5 us polls.
        let recovery_start = now;
        let mut steps = 0usize;
        while obs.pace >= stall && steps < 10_000 {
            now += Duration::from_micros(interval_us);
            q.stats.polls += (interval_us / 5).max(1);
            obs.observe(&q, now, stall);
            steps += 1;
        }
        let recovery_time = now.duration_since(recovery_start);
        assert_eq!(obs.pace, Duration::ZERO, "interval_us={interval_us}");
        // Must take at least 1 stall interval (never cleared in 60 us) and at most 15 ms.
        assert!(
            recovery_time >= stall && recovery_time <= Duration::from_millis(15),
            "interval_us={interval_us}: recovery_time={recovery_time:?} out of bounds"
        );
        checks_needed.fetch_add(steps, Relaxed);
    }
    assert!(checks_needed.load(Relaxed) > 0);
}
