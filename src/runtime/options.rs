//! Cold-path configuration. User callbacks always run outside queue locks.

use super::{Builder, Handle, Runtime};
use std::fmt;
use std::future::{Future, poll_fn};
use std::pin::pin;
use std::sync::Arc;
use std::thread;

pub(crate) type Callback = Arc<dyn Fn() + Send + Sync>;

#[derive(Default, Clone)]
pub(crate) struct Threads {
    #[cfg(all(feature = "rt", tokio_unstable))]
    pub(crate) inspection: super::inspection::Inspection,
    pub name: Option<Arc<str>>,
    thread_name: Option<Arc<str>>,
    #[cfg(feature = "rt")]
    keep_alive: Option<std::time::Duration>,
    pub stack: Option<usize>,
    pub start: Option<Callback>,
    pub stop: Option<Callback>,
    pub park: Option<Callback>,
    pub unpark: Option<Callback>,
    #[cfg(all(feature = "rt", tokio_unstable))]
    pub seed: Option<tokio::runtime::RngSeed>,
    #[cfg(all(feature = "rt", tokio_unstable))]
    pub shutdown_on_panic: bool,
}

impl fmt::Debug for Threads {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Threads")
            .field("name", &self.name)
            .field("thread_name", &self.thread_name)
            .field("stack", &self.stack)
            .finish_non_exhaustive()
    }
}

impl Threads {
    pub(crate) fn worker(&self, name: String) -> thread::Builder {
        let mut thread =
            thread::Builder::new().name(self.thread_name.as_deref().map_or(name, str::to_owned));
        if let Some(n) = self.stack {
            thread = thread.stack_size(n);
        }
        thread
    }

    // A panic on a background worker must not strand an owner. A caller
    // driving its own reactor instead gets the panic back from block_on.
    pub(crate) fn invoke(f: &Callback) {
        crate::task::isolate(|| f());
    }

    pub(crate) fn run(&self, work: impl FnOnce()) {
        if let Some(start) = &self.start {
            Self::invoke(start);
        }
        work();
        if let Some(stop) = &self.stop {
            Self::invoke(stop);
        }
    }

    #[cfg(feature = "rt")]
    pub(crate) fn blocking(&self, b: &mut tokio::runtime::Builder) {
        #[cfg(tokio_unstable)]
        self.inspection.configure(b);
        if let Some(name) = &self.name {
            b.name(name.as_ref());
        }
        if let Some(name) = &self.thread_name {
            b.thread_name(name.as_ref());
        }
        if let Some(duration) = self.keep_alive {
            b.thread_keep_alive(duration);
        }
        if let Some(n) = self.stack {
            b.thread_stack_size(n);
        }
        if let Some(start) = self.start.clone() {
            b.on_thread_start(move || Self::invoke(&start));
        }
        if let Some(stop) = self.stop.clone() {
            b.on_thread_stop(move || Self::invoke(&stop));
        }
        #[cfg(tokio_unstable)]
        if let Some(seed) = self.seed.clone() {
            b.rng_seed(seed);
        }
    }

    #[cfg(feature = "rt")]
    pub(super) fn caller(&self, b: &mut tokio::runtime::Builder) {
        self.blocking(b);
        if let Some(park) = self.park.clone() {
            b.on_thread_park(move || park());
        }
        if let Some(unpark) = self.unpark.clone() {
            b.on_thread_unpark(move || unpark());
        }
        #[cfg(tokio_unstable)]
        if self.shutdown_on_panic {
            b.unhandled_panic(tokio::runtime::UnhandledPanic::ShutdownRuntime);
        }
    }
}

impl Builder {
    /// Give the runtime a nonblank name, retrievable with [`Handle::name`].
    #[track_caller]
    pub fn name(&mut self, name: impl Into<String>) -> &mut Self {
        let name = name.into();
        assert!(!name.trim().is_empty(), "runtime name shouldn't be empty");
        self.threads.name = Some(name.into());
        self
    }

    /// Name scheduler workers, replacement workers and blocking pool threads.
    /// This leaves the caller's thread and the runtime's [name](Self::name)
    /// unchanged.
    pub fn thread_name(&mut self, name: impl Into<String>) -> &mut Self {
        self.threads.thread_name = Some(name.into().into());
        self
    }

    /// Set the idle lifetime of a thread in the Tokio blocking pool.
    /// Parked async workers keep their normal lifetime.
    #[cfg(feature = "rt")]
    pub fn thread_keep_alive(&mut self, duration: std::time::Duration) -> &mut Self {
        self.threads.keep_alive = Some(duration);
        self
    }

    /// Set the worker, explicit replacement and blocking pool stack size.
    pub fn thread_stack_size(&mut self, size: usize) -> &mut Self {
        self.threads.stack = Some(size);
        self
    }

    /// Run a callback when each pool, replacement or blocking thread starts.
    pub fn on_thread_start(&mut self, f: impl Fn() + Send + Sync + 'static) -> &mut Self {
        self.threads.start = Some(Arc::new(f));
        self
    }

    /// Run a callback before each pool, replacement or blocking thread exits.
    pub fn on_thread_stop(&mut self, f: impl Fn() + Send + Sync + 'static) -> &mut Self {
        self.threads.stop = Some(Arc::new(f));
        self
    }

    /// Run before a worker or current-thread driver goes to sleep.
    /// Submitting from this callback is allowed. Check a condition first to
    /// avoid a loop of spawning another task on every attempted wait.
    pub fn on_thread_park(&mut self, f: impl Fn() + Send + Sync + 'static) -> &mut Self {
        self.threads.park = Some(Arc::new(f));
        self
    }

    /// Run when returning from a wait on a pool worker or current-thread driver.
    pub fn on_thread_unpark(&mut self, f: impl Fn() + Send + Sync + 'static) -> &mut Self {
        self.threads.unpark = Some(Arc::new(f));
        self
    }

    /// Set the maximum interval between inbox checks while draining local
    /// work. Owners check sooner at idle and after a streak of hot tasks.
    /// The default is 16 polls. This never probes another owner's queue.
    #[track_caller]
    pub fn global_queue_interval(&mut self, interval: u32) -> &mut Self {
        assert!(interval > 0, "global_queue_interval must be non-zero");
        self.inbox_interval = interval;
        self
    }

    /// Seed Tokio's randomized operations such as `select!`. Unslow's
    /// scheduler uses no random search.
    #[cfg(all(feature = "rt", tokio_unstable))]
    pub fn rng_seed(&mut self, seed: tokio::runtime::RngSeed) -> &mut Self {
        self.threads.seed = Some(seed);
        self
    }

    /// Shut down a caller-driven runtime when an ordinary task panics.
    #[cfg(all(feature = "rt", tokio_unstable))]
    #[track_caller]
    pub fn unhandled_panic(&mut self, policy: tokio::runtime::UnhandledPanic) -> &mut Self {
        let shutdown = matches!(policy, tokio::runtime::UnhandledPanic::ShutdownRuntime);
        assert!(
            !shutdown || self.current_thread,
            "shutdown on panic requires a current-thread runtime"
        );
        self.threads.shutdown_on_panic = shutdown;
        self
    }
}

impl Handle {
    /// Name assigned by [`Builder::name`].
    pub fn name(&self) -> Option<&str> {
        self.core.config.threads.name.as_deref()
    }

    /// Enter the handle on each poll, without scheduling the future as a job.
    pub fn wrap<F: Future>(&self, future: F) -> impl Future<Output = F::Output> + use<F> {
        let handle = self.clone();
        async move {
            let mut future = pin!(future);
            poll_fn(|cx| {
                let _guard = handle.enter();
                future.as_mut().poll(cx)
            })
            .await
        }
    }
}

impl Runtime {
    /// Enter this runtime on each poll. See [`Handle::wrap`].
    pub fn wrap<F: Future>(&self, future: F) -> impl Future<Output = F::Output> + use<F> {
        self.handle.wrap(future)
    }
}
