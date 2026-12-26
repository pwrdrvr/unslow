//! Task identity. A range allocation keeps a global read-modify-write off
//! almost every spawn. Ids carry a separate tag for Tokio's local/blocking
//! tasks, whose public identifier is opaque.

use std::cell::Cell;
use std::fmt;
use std::num::NonZeroU64;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

thread_local! {
    static NEXT: Cell<u64> = const { Cell::new(0) };
    static RUNNING: Cell<Option<NonZeroU64>> = const { Cell::new(None) };
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
enum Source {
    Owner(NonZeroU64),
    #[cfg(feature = "tokio")]
    Driver(tokio::task::Id),
}

/// Opaque task identifier. Identifiers do not encode ordering or placement.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Id(Source);

impl fmt::Display for Id {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self.0 {
            Source::Owner(n) => n.fmt(f),
            #[cfg(feature = "tokio")]
            Source::Driver(id) => write!(f, "tokio-{id}"),
        }
    }
}

impl Id {
    pub(super) fn next() -> NonZeroU64 {
        const RANGE: u64 = 1024;
        static FIRST: AtomicU64 = AtomicU64::new(RANGE);
        NEXT.with(|slot| {
            let mut n = slot.get();
            if n & (RANGE - 1) == 0 {
                n = FIRST.load(Relaxed);
                loop {
                    let end = n.checked_add(RANGE).expect("task identifiers exhausted");
                    match FIRST.compare_exchange_weak(n, end, Relaxed, Relaxed) {
                        Ok(_) => break,
                        Err(new) => n = new,
                    }
                }
            }
            slot.set(n + 1);
            NonZeroU64::new(n).unwrap()
        })
    }

    pub(super) fn owner(id: NonZeroU64) -> Self {
        Id(Source::Owner(id))
    }

    #[cfg(feature = "tokio")]
    pub(super) fn driver(id: tokio::task::Id) -> Self {
        Id(Source::Driver(id))
    }
}

#[must_use]
pub(super) struct Running(Option<NonZeroU64>);

pub(super) fn enter(id: NonZeroU64) -> Running {
    replace(Some(id))
}

#[cfg(feature = "tokio")]
pub(super) fn current() -> Option<NonZeroU64> {
    RUNNING.get()
}

pub(super) fn replace(id: Option<NonZeroU64>) -> Running {
    Running(RUNNING.replace(id))
}

impl Drop for Running {
    fn drop(&mut self) {
        RUNNING.set(self.0);
    }
}

/// Identifier of the running task, if any. A `block_on` root has no ID.
pub fn try_id() -> Option<Id> {
    if let Some(id) = RUNNING.get() {
        return Some(Id::owner(id));
    }
    #[cfg(feature = "tokio")]
    return tokio::task::try_id().map(Id::driver);
    #[cfg(not(feature = "tokio"))]
    None
}

/// Identifier of the running task. Panics outside a task.
#[track_caller]
pub fn id() -> Id {
    try_id().expect("task identity requires a running task")
}
