//! An experimental request boundary for ordinary Rayon jobs.
//!
//! The caller supplies a stable stream ID. One root enters a pool, then all
//! joins, iterators and borrowed scopes keep Rayon's usual semantics there.
//! A receiver awaits an owned result without blocking an executor worker.
//! Use a bounded number of concurrent requests at the caller.
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use tokio::sync::oneshot;

#[derive(Clone, Copy, Debug)]
pub enum Placement {
    /// One shared pool. Reference for the cost of the async boundary.
    Shared,
    /// One group of Rayon workers per lane. A stream keeps the same lane.
    Home { width: usize },
    /// Prefer home and move a whole root if its lane has queued work.
    Spare { width: usize },
}

#[repr(align(128))]
struct Occupancy(AtomicUsize);

struct Lane {
    pool: rayon::ThreadPool,
    pending: Arc<Occupancy>,
}

struct Ticket(Arc<Occupancy>);
impl Drop for Ticket {
    fn drop(&mut self) {
        self.0.0.fetch_sub(1, Relaxed);
    }
}

/// A fixed total number of Rayon threads shared between all lanes.
/// No per-request pools, dedicated dispatcher, or borrowed cross-runtime jobs.
pub struct CpuLanes {
    lanes: Box<[Lane]>,
    width: usize,
    adaptive: bool,
}

impl CpuLanes {
    pub fn new(threads: usize, placement: Placement) -> Result<Self, rayon::ThreadPoolBuildError> {
        let width = match placement {
            Placement::Shared => threads,
            Placement::Home { width } | Placement::Spare { width } => width,
        };
        assert!(threads > 0 && width > 0 && threads.is_multiple_of(width));
        let mut lanes = Vec::with_capacity(threads / width);
        for lane in 0..threads / width {
            let pool = rayon::ThreadPoolBuilder::new()
                .num_threads(width)
                .thread_name(move |i| format!("cpu-{lane}-{i}"))
                .build()?;
            lanes.push(Lane {
                pool,
                pending: Arc::new(Occupancy(AtomicUsize::new(0))),
            });
        }
        Ok(Self {
            lanes: lanes.into_boxed_slice(),
            width,
            adaptive: matches!(placement, Placement::Spare { .. }),
        })
    }

    fn reserve(&self, stream: usize) -> (&Lane, Option<Ticket>) {
        let index = stream % self.lanes.len();
        let home = &self.lanes[index];
        if !self.adaptive || self.lanes.len() == 1 {
            return (home, None);
        }
        let reserve = |lane: &Lane| {
            lane.pending
                .0
                .fetch_update(Relaxed, Relaxed, |count| {
                    (count < self.width).then_some(count + 1)
                })
                .is_ok()
        };
        // Only inspect other lanes when home has no room. Counts cover
        // queued and running roots, not the number of stolen descendants.
        for offset in 0..self.lanes.len() {
            let lane = &self.lanes[(index + offset) % self.lanes.len()];
            if reserve(lane) {
                return (lane, Some(Ticket(lane.pending.clone())));
            }
        }
        home.pending.0.fetch_add(1, Relaxed);
        (home, Some(Ticket(home.pending.clone())))
    }

    /// The request and its output must be owned. The job may use ordinary
    /// borrowing joins or scopes internally. Panics resume on the caller.
    /// Dropping the future can skip a queued job. Running jobs finish.
    pub async fn call<F, R>(&self, stream: usize, work: F) -> R
    where
        F: FnOnce() -> R + Send + 'static,
        R: Send + 'static,
    {
        let (lane, ticket) = self.reserve(stream);
        let (tx, rx) = oneshot::channel();
        lane.pool.spawn(move || {
            let result = catch_unwind(AssertUnwindSafe(|| {
                if tx.is_closed() {
                    drop(work);
                    None
                } else {
                    Some(work())
                }
            }));
            drop(ticket);
            let _ = tx.send(result);
        });
        match rx.await.expect("CPU pool dropped a request") {
            Ok(Some(result)) => result,
            Ok(None) => unreachable!("a live receiver cannot have been closed"),
            Err(panic) => resume_unwind(panic),
        }
    }
}
