//! A Tokio clock that is driven by the callers, never a background thread.

use super::{Builder, Config, Core, Handle, JoinHandle, Runtime, Scope, context};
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

    fn clock_builder(&self) -> tokio::runtime::Builder {
        let mut builder = tokio::runtime::Builder::new_current_thread();
        // Let the current-thread scheduler use its ordinary bounded batch.
        // A root that wakes itself must not cut short unrelated registrations.
        self.drivers.apply(&mut builder);
        self.threads.caller(&mut builder);
        #[cfg(feature = "test-util")]
        builder.start_paused(self.drivers.paused.unwrap_or(false));
        builder
    }

    fn bind_clock(
        &self,
        config: Config,
        driver: &tokio::runtime::Handle,
    ) -> (Handle, watch::Receiver<()>) {
        let core = Core::new(config, Some(driver.clone()));
        core.caller_clock.set(()).unwrap();
        if self.fifo_only {
            core.disable_hot_slot();
        }
        // A strong Handle in the adapter would retain the queue containing
        // its own parked waker. Only upgrade for the duration of a turn.
        let weak = Arc::downgrade(&core);
        let adapter = async move {
            let mut remaining = None;
            while let current_thread::Turn::Yield =
                poll_fn(|cx| current_thread::clock_turn(&weak, cx, &mut remaining)).await
            {
                // Publish a self-woken child before yielding to the reactor.
                // A woken caller can return and leave that job for its successor.
                tokio::task::yield_now().await;
            }
        };
        let stopped = start_adapter(driver, adapter);
        (Handle { core }, stopped)
    }

    pub(super) fn build_clock(&self, config: Config) -> io::Result<Runtime> {
        let runtime = self.clock_builder().build()?;
        let (handle, stopped) = self.bind_clock(config, runtime.handle());
        Ok(Runtime {
            handle,
            threads: Vec::new(),
            background: false,
            driver: None,
            clock: Some(Clock { runtime, stopped }),
        })
    }

    /// Run local futures on the creator and ordinary tasks on the caller-driven
    /// Unslow lane. This requires a current-thread builder with no separate driver.
    pub fn build_local(&self, options: super::LocalOptions) -> io::Result<LocalRuntime> {
        assert!(
            self.current_thread && !self.drivers.independent,
            "a LocalRuntime requires a caller-driven current-thread builder"
        );
        let config = self.config()?;
        let runtime = self.clock_builder().build_local(options)?;
        let (handle, stopped) = self.bind_clock(config, runtime.handle());
        Ok(LocalRuntime {
            runtime: Some(runtime),
            handle,
            stopped,
        })
    }
}

fn start_adapter(
    driver: &tokio::runtime::Handle,
    adapter: impl Future<Output = ()> + Send + 'static,
) -> watch::Receiver<()> {
    let (alive, stopped) = watch::channel(());
    drop(driver.spawn(async move {
        let _alive = alive;
        adapter.await;
    }));
    stopped
}

async fn drive<F: Future>(
    handle: &Handle,
    mut stopped: watch::Receiver<()>,
    future: F,
) -> F::Output {
    // Tokio serializes access to its current-thread core, including
    // the adapter, but each caller still polls its own borrowed root.
    // A detached adapter panic must wake every caller, including later
    // calls. Normal child panics are caught by the Unslow task itself.
    tokio::select! {
        biased;
        _ = stopped.changed() => {
            handle.core.close();
            #[cfg(tokio_unstable)]
            if handle.core.config.threads.shutdown_on_panic {
                panic!("a spawned task panicked and the runtime is configured to shut down on unhandled panic");
            }
            panic!("Unslow caller scheduler stopped");
        },
        output = future => output,
    }
}

impl Clock {
    pub(super) fn block_on<F: Future>(&self, handle: &Handle, future: F) -> F::Output {
        context::assert_can_block();
        let _scope = context::guard(handle, Scope::Caller);
        self.runtime
            .block_on(drive(handle, self.stopped.clone(), future))
    }

    pub(super) fn shutdown(self) {
        // The Unslow queue is already closed. Drop the adapter and stock
        // tasks even if the runtime is being dropped in another async poll.
        self.runtime.shutdown_background();
    }
}

/// A runtime tied to its creating thread. Tokio owns the reactor and local
/// `!Send` tasks. Ordinary `spawn` jobs run through Unslow's caller lane.
#[derive(Debug)]
pub struct LocalRuntime {
    handle: Handle,
    runtime: Option<tokio::runtime::LocalRuntime>,
    stopped: watch::Receiver<()>,
}

impl LocalRuntime {
    /// Create a local runtime with I/O and timers enabled.
    pub fn new() -> io::Result<Self> {
        Builder::new_current_thread()
            .enable_all()
            .build_local(Default::default())
    }

    /// Submission handle for ordinary jobs, including from other threads.
    pub fn handle(&self) -> &Handle {
        &self.handle
    }

    /// Enter both Unslow and the local reactor on the creator thread.
    pub fn enter(&self) -> super::EnterGuard<'_> {
        self.handle.enter()
    }

    /// Schedule a local future that cannot leave this thread.
    #[track_caller]
    pub fn spawn_local<F>(&self, future: F) -> JoinHandle<F::Output>
    where
        F: Future + 'static,
        F::Output: 'static,
    {
        JoinHandle::driver(self.runtime.as_ref().unwrap().spawn_local(future))
    }

    /// Schedule a movable future on Unslow's caller lane.
    #[cfg_attr(all(feature = "tokio", tokio_unstable), track_caller)]
    pub fn spawn<F>(&self, future: F) -> JoinHandle<F::Output>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        self.handle.spawn(future)
    }

    /// Run a closure on the reactor's blocking pool.
    pub fn spawn_blocking<F, R>(&self, f: F) -> JoinHandle<R>
    where
        F: FnOnce() -> R + Send + 'static,
        R: Send + 'static,
    {
        self.handle.spawn_blocking(f)
    }

    /// Drive both local and ordinary jobs until the supplied root completes.
    pub fn block_on<F: Future>(&self, future: F) -> F::Output {
        context::assert_can_block();
        let _scope = context::guard(&self.handle, Scope::Caller);
        self.runtime
            .as_ref()
            .unwrap()
            .block_on(drive(&self.handle, self.stopped.clone(), future))
    }

    /// Return Unslow metrics. Local jobs belong to the reactor.
    pub fn metrics(&self) -> super::Metrics {
        self.handle.metrics()
    }

    /// Cancel pending futures and bound the wait for blocking jobs.
    pub fn shutdown_timeout(mut self, duration: std::time::Duration) {
        self.handle.core.close();
        self.runtime.take().unwrap().shutdown_timeout(duration);
    }

    /// Cancel pending futures without waiting for blocking jobs.
    pub fn shutdown_background(self) {
        drop(self)
    }
}

impl Drop for LocalRuntime {
    fn drop(&mut self) {
        if let Some(runtime) = self.runtime.take() {
            self.handle.core.close();
            runtime.shutdown_background();
        }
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
        let stopped = start_adapter(stock.handle(), async { panic!("adapter failure") });
        let clock = Clock {
            runtime: stock,
            stopped,
        };
        for _ in 0..2 {
            let job = rt.spawn(pending::<()>());
            let result = catch_unwind(AssertUnwindSafe(|| {
                clock.block_on(rt.handle(), pending::<()>())
            }));
            let error = result.unwrap_err();
            assert_eq!(
                error.downcast_ref::<&str>().copied(),
                Some("Unslow caller scheduler stopped")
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
