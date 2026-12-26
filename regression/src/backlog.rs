// Adapted from benches/examples/scheduler_backlog.rs. See SOURCES.md and licenses/.
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};
use tokio::task::JoinHandle;

#[derive(Clone, Copy)]
struct Trace {
    case: &'static str,
    workers: usize,
    rounds: usize,
    recovery_us: u64,
}

impl Trace {
    fn width(self) -> usize {
        if self.case == "overflow" { 10_000 } else { 128 }
    }

    fn producers(self) -> usize {
        if self.case == "saturated" {
            self.workers
        } else {
            1
        }
    }

    fn stall(self, wave: usize) -> Duration {
        Duration::from_micros(match self.case {
            "stalled" | "overflow" => 10_000,
            "consecutive" => 3_000,
            "saturated" => 2_000,
            // Use the same explicit reference duration for both builds.
            // Do not derive the workload from scheduler environment flags.
            "recovery" => self.recovery_us * [4, 5, 6][wave % 3] / 5,
            _ => 0,
        })
    }

    fn steps(self, slot: usize) -> usize {
        match self.case {
            "consecutive" if slot < 2 => 1_000_000,
            "alternating" if slot % 2 == 0 => 30_000,
            _ => 8,
        }
    }
}

fn work(slot: usize, steps: usize) -> u64 {
    let mut state = std::hint::black_box(slot as u64 + 1);
    for _ in 0..steps {
        state = state.wrapping_mul(0x9e3779b97f4a7c15).rotate_left(13);
    }
    state
}

// A separate counter per slot avoids a shared fetch_add on every task.
// Each producer reuses its slots after all children in a wave have joined.
type Slots = Vec<Arc<AtomicUsize>>;

struct Sample {
    id: usize,
    value: u64,
    submitted: Instant,
    started: Instant,
    completed: Instant,
    remote: bool,
}

struct Wave {
    tasks: Vec<JoinHandle<Sample>>,
    flush: JoinHandle<()>,
    stall_start: Instant,
    stall_end: Instant,
}

// No await between publishing the first child and returning the queue's
// owner to the scheduler. Even the last measured child is displaced from
// the LIFO slot into FIFO by an unmeasured, empty task.
fn publish(trace: Trace, wave: usize, first: usize, slots: &[Arc<AtomicUsize>]) -> Wave {
    let owner = std::thread::current().id();
    let mut tasks = Vec::with_capacity(trace.width());
    for (slot, counter) in slots.iter().enumerate() {
        let id = first + slot;
        let steps = trace.steps(slot);
        let counter = counter.clone();
        let submitted = Instant::now();
        tasks.push(tokio::spawn(async move {
            let started = Instant::now();
            let remote = std::thread::current().id() != owner;
            let value = work(slot, steps) ^ id as u64;
            assert_eq!(counter.fetch_add(1, Relaxed), wave, "duplicate job {id}");
            Sample {
                id,
                value,
                submitted,
                started,
                completed: Instant::now(),
                remote,
            }
        }));
    }
    let flush = tokio::spawn(async {});
    let duration = trace.stall(wave);
    let stall_start = Instant::now();
    while stall_start.elapsed() < duration {
        std::hint::spin_loop();
    }
    Wave {
        tasks,
        flush,
        stall_start,
        stall_end: Instant::now(),
    }
}

#[derive(Default)]
struct Summary {
    ns: Vec<u64>,
    completion_ns: Vec<u64>,
    remote_polls: usize,
    pre_stall: usize,
    rescued: usize,
}

async fn trace_jobs(trace: Trace, counters: &[Arc<Slots>], values: &[u64]) -> Summary {
    let count = trace.width() * trace.producers() * trace.rounds;
    let mut summary = Summary {
        ns: Vec::with_capacity(count),
        completion_ns: Vec::with_capacity(count),
        ..Summary::default()
    };
    for wave in 0..trace.rounds {
        if trace.case == "burst" {
            // Only the external block_on thread sleeps between waves.
            std::thread::sleep(Duration::from_millis(1));
        }
        let mut owners = Vec::with_capacity(trace.producers());
        let mut starts = Vec::new();
        for (lane, slots) in counters.iter().enumerate() {
            let slots = slots.clone();
            let first = (wave * trace.producers() + lane) * trace.width();
            if trace.case == "saturated" {
                // Submit one owner at a time. A batch of injected owners
                // might otherwise queue behind an owner awaiting its peers.
                let (ready, ack) = mpsc::channel();
                let (go, wait) = mpsc::channel();
                owners.push(tokio::spawn(async move {
                    ready.send(()).unwrap();
                    wait.recv_timeout(Duration::from_secs(5)).unwrap();
                    publish(trace, wave, first, &slots)
                }));
                ack.recv_timeout(Duration::from_secs(5)).unwrap();
                starts.push(go);
            } else {
                owners.push(tokio::spawn(
                    async move { publish(trace, wave, first, &slots) },
                ));
            }
        }
        for go in starts {
            go.send(()).unwrap();
        }
        for owner in owners {
            let batch = owner.await.unwrap();
            batch.flush.await.unwrap();
            for (slot, task) in batch.tasks.into_iter().enumerate() {
                let sample = task.await.unwrap();
                // Handles are joined in submission order, not poll order.
                let id = summary.ns.len();
                assert_eq!(sample.id, id);
                assert_eq!(sample.value, values[slot] ^ id as u64, "wrong job {id}");
                summary.remote_polls += usize::from(sample.remote);
                if sample.started < batch.stall_start {
                    summary.pre_stall += 1;
                } else if sample.started < batch.stall_end && !trace.stall(wave).is_zero() {
                    summary.rescued += 1;
                }
                let wait = sample.started.duration_since(sample.submitted);
                let elapsed = sample.completed.duration_since(sample.submitted);
                summary.ns.push(wait.as_nanos() as u64);
                summary.completion_ns.push(elapsed.as_nanos() as u64);
            }
        }
    }
    assert_eq!(summary.ns.len(), count);
    summary
}

pub(super) fn run(
    rt: &tokio::runtime::Runtime,
    case: &'static str,
    workers: usize,
    rounds: usize,
) -> serde_json::Value {
    let recovery_us = 250;
    let trace = Trace {
        case,
        workers,
        rounds,
        recovery_us,
    };
    let values: Vec<_> = (0..trace.width())
        .map(|slot| work(slot, trace.steps(slot)))
        .collect();
    let counters: Vec<Arc<Slots>> = (0..trace.producers())
        .map(|_| {
            Arc::new(
                (0..trace.width())
                    .map(|_| Arc::new(AtomicUsize::new(0)))
                    .collect(),
            )
        })
        .collect();

    let start = crate::usage::Window::start();
    let mut summary = rt.block_on(trace_jobs(trace, &counters, &values));
    let mut row = start.finish();
    for slots in counters {
        for counter in slots.iter() {
            assert_eq!(
                counter.load(Relaxed),
                rounds,
                "missing or duplicate completion"
            );
        }
    }

    row["ops"] = summary.ns.len().into();
    row["primary"] = crate::usage::tails(&mut summary.ns);
    row["secondary"] = crate::usage::tails(&mut summary.completion_ns);
    row["remote_polls"] = summary.remote_polls.into();
    row["pre_stall"] = summary.pre_stall.into();
    row["rescued"] = summary.rescued.into();
    row
}
