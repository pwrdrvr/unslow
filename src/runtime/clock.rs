//! A Tokio clock that is driven by the callers, never a background thread.

use super::{Builder, Config, Core, Handle, Runtime, Scope, context};
use crate::scheduler::current_thread;
use std::future::{Future, poll_fn};
use std::io;
use std::sync::Arc;
use tokio::sync::watch;

pub(super) struct Clock {
    runtime: tokio::runtime::Runtime,
    stopped: watch::Receiver<()>,
}

impl Builder {
    /// Opt into a caller-driven Tokio test clock on a current-thread runtime.
    ///
    /// Pass `true` to start paused or `false` to allow pausing later with
    /// [`crate::time::pause`]. Use [`Self::enable_time`] to enable timers.
    /// The clock, I/O and spawned tasks progress inside [`Runtime::block_on`].
    /// Building a multi-thread runtime with a paused clock panics.
    ///
    /// One internal Tokio task drives the Unslow queue, one poll per turn.
    /// A direct call to Tokio's task ID API in a child sees that shared ID.
    #[cfg(feature = "test-util")]
    pub fn start_paused(&mut self, paused: bool) -> &mut Self {
        self.drivers.paused = Some(paused);
        self
    }

    pub(super) fn build_clock(&self, config: Config) -> io::Result<Runtime> {
        let mut builder = tokio::runtime::Builder::new_current_thread();
        // Give a woken root and the reactor a turn between child polls.
        builder.event_interval(1);
        self.drivers.apply(&mut builder);
        #[cfg(feature = "test-util")]
        builder.start_paused(self.drivers.paused.unwrap_or(false));
        let runtime = builder.build()?;
        let core = Core::new(config, Some(runtime.handle().clone()));
        core.caller_clock.set(()).unwrap();
        if self.fifo_only {
            core.disable_hot_slot();
        }
        // A strong Handle in the adapter would retain the queue containing
        // its own parked waker. Only upgrade for the duration of a turn.
        let weak = Arc::downgrade(&core);
        let adapter = poll_fn(move |cx| current_thread::clock_turn(&weak, cx));
        Ok(Runtime {
            handle: Handle { core },
            threads: Vec::new(),
            background: false,
            driver: None,
            clock: Some(Clock::new(runtime, adapter)),
        })
    }
}

impl Clock {
    fn new(
        runtime: tokio::runtime::Runtime,
        adapter: impl Future<Output = ()> + Send + 'static,
    ) -> Self {
        let (alive, stopped) = watch::channel(());
        drop(runtime.spawn(async move {
            let _alive = alive;
            adapter.await;
        }));
        Self { runtime, stopped }
    }

    pub(super) fn block_on<F: Future>(&self, handle: &Handle, future: F) -> F::Output {
        context::assert_can_block();
        let _scope = context::guard(handle, Scope::Caller);
        // Tokio serializes access to its current-thread core, including
        // the adapter, but each caller still polls its own borrowed root.
        // A detached adapter panic must wake every caller, including later
        // calls. Normal child panics are caught by the Unslow task itself.
        let mut stopped = self.stopped.clone();
        self.runtime.block_on(async {
            tokio::select! {
                biased;
                _ = stopped.changed() => {
                    handle.core.close();
                    panic!("Unslow test clock scheduler stopped");
                },
                output = future => output,
            }
        })
    }

    pub(super) fn shutdown(self) {
        // The Unslow queue is already closed. Drop the adapter and stock
        // tasks even if the runtime is being dropped in another async poll.
        self.runtime.shutdown_background();
    }
}

#[cfg(all(feature = "test-util", test))]
mod tests {
    use super::*;
    use std::future::pending;
    use std::panic::{AssertUnwindSafe, catch_unwind};

    #[test]
    fn adapter_failure_interrupts_pending_and_later_roots() {
        let rt = Builder::new_current_thread().build().unwrap();
        let stock = tokio::runtime::Builder::new_current_thread()
            .build()
            .unwrap();
        let clock = Clock::new(stock, async { panic!("adapter failure") });
        for _ in 0..2 {
            let job = rt.spawn(pending::<()>());
            let result = catch_unwind(AssertUnwindSafe(|| {
                clock.block_on(rt.handle(), pending::<()>())
            }));
            let error = result.unwrap_err();
            assert_eq!(
                error.downcast_ref::<&str>().copied(),
                Some("Unslow test clock scheduler stopped")
            );
            assert!(crate::block_on(job).unwrap_err().is_cancelled());
        }
    }

    #[test]
    fn parked_adapter_does_not_own_the_core() {
        let rt = Builder::new_current_thread()
            .enable_time()
            .start_paused(true)
            .build()
            .unwrap();
        rt.block_on(crate::yield_now());
        assert_eq!(Arc::strong_count(&rt.handle.core), 1);
        let weak = Arc::downgrade(&rt.handle.core);
        drop(rt);
        assert!(weak.upgrade().is_none());
    }
}
