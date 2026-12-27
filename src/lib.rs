//! A locality-first executor for `Send` futures. Roots are distributed among
//! owner queues. Descendants and wakeups return to the same owner unless the
//! scheduler observes overload, excessive delay, or a stalled poll.
//!
//! ```
//! let rt = unslow::runtime::Builder::new_multi_thread()
//!     .cpu_budget(2).threads_per_cpu(4).busy_target(25).build()?;
//! let answer = rt.block_on(async {
//!     unslow::spawn(async {
//!         let child = unslow::spawn(async { 21 });
//!         2 * child.await.unwrap()
//!     }).await.unwrap()
//! });
//! assert_eq!(answer, 42);
//! # Ok::<(), std::io::Error>(())
//! ```
//!
//! Feature `tokio` supplies I/O and timers on a dedicated pool driver
//! or on the current-thread caller. Use
//! `use unslow as tokio;` in the consumer module to route `tokio::spawn` here.
//! Calls compiled against the original Tokio crate still go to Tokio.
#![deny(unsafe_op_in_unsafe_fn)]
#![warn(missing_docs)]

mod context;
pub mod runtime;
mod scheduler;
pub mod task;

pub use context::{block_on, worker_id};
pub use runtime::{Builder, Handle, Metrics, Runtime};
pub use task::{JoinError, JoinHandle, spawn, yield_now};

#[cfg(feature = "fs")]
pub use tokio::fs;
#[cfg(feature = "net")]
pub use tokio::net;
#[cfg(feature = "process")]
pub use tokio::process;
#[cfg(feature = "signal")]
pub use tokio::signal;
#[cfg(feature = "sync")]
pub use tokio::sync;
#[cfg(feature = "rt")]
pub use tokio::task_local;
#[cfg(any(feature = "io-util", feature = "macros", feature = "sync"))]
pub use tokio::{io, pin};
#[cfg(feature = "macros")]
pub use tokio::{join, macros, main, select, test, try_join};

/// Tokio timers on the runtime's configured clock.
#[cfg(feature = "time")]
pub mod time {
    pub use tokio::time::*;

    /// Pause virtual time on a caller-driven current-thread runtime.
    #[cfg(feature = "test-util")]
    #[track_caller]
    pub fn pause() {
        if let Some(handle) = crate::context::current() {
            assert!(
                handle.core.config.workers == 0 && handle.core.caller_clock.get().is_some(),
                "pausing time requires a caller-driven current-thread runtime"
            );
        }
        tokio::time::pause()
    }
}

use std::sync::{Mutex, MutexGuard};

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}
