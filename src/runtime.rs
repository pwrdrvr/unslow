//! Runtime construction, submission, and observability.

#[cfg(feature = "rt")]
mod clock;
#[cfg(all(tokio_unstable, feature = "taskdump"))]
pub mod dump;
#[cfg(feature = "rt")]
pub use clock::LocalRuntime;
#[cfg(feature = "rt")]
pub use tokio::runtime::LocalOptions;

#[cfg(all(feature = "rt", tokio_unstable))]
pub(crate) mod inspection;
#[cfg(all(feature = "rt", tokio_unstable))]
pub use inspection::{
    HistogramConfiguration, HistogramScale, InvalidHistogramConfiguration, LogHistogram,
    LogHistogramBuilder, TaskMeta,
};
mod options;
pub(crate) use options::Threads;
#[cfg(all(feature = "rt", tokio_unstable))]
pub use tokio::runtime::RngSeed;

pub use crate::context::{EnterGuard, TryCurrentError};
#[cfg(all(feature = "rt", tokio_unstable))]
pub use tokio::runtime::UnhandledPanic;
#[cfg(feature = "rt")]
pub use tokio::runtime::is_rt_shutdown_err;

use crate::context::{self, Scope};
use crate::scheduler::Core;
#[cfg(feature = "rt")]
use crate::scheduler::IoGate;
use crate::task::{JoinHandle, accepted_or_cancelled};
use std::fmt;
use std::future::Future;
use std::io;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::thread;
use std::time::Duration;

/// Opaque identifier shared by all handles to a runtime.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Hash)]
pub struct Id(u64);

impl Id {
    pub(crate) fn next() -> Id {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        Id(NEXT.fetch_add(1, Ordering::Relaxed))
    }
}

impl fmt::Display for Id {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

/// Scheduler selected by the runtime builder.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[non_exhaustive]
pub enum RuntimeFlavor {
    /// Tasks run only while a caller drives the runtime.
    CurrentThread,
    /// Workers drive spawned tasks independently of the caller.
    MultiThread,
}

/// The active runtime worker index. On a current-thread runtime only the
/// caller that owns the scheduler sees zero, even during its root future.
pub fn worker_index() -> Option<usize> {
    crate::worker_id().or_else(context::caller_index)
}

pub(crate) struct Config {
    pub threads: Threads,
    pub inbox_interval: u32,
    pub cpu_budget: usize,
    pub workers: usize,
    pub owners: usize,
    pub stall: Duration,
    pub interval: Duration,
    pub delay: Duration,
    pub cooldown: Duration,
    pub overload: usize,
    pub block_on_batching: bool,
    pub peer_recovery: bool,
    #[cfg(feature = "rt")]
    pub(crate) max_blocking: Option<usize>,
}

#[cfg(feature = "rt")]
#[derive(Clone, Copy, Debug, Default)]
struct Drivers {
    io: bool,
    time: bool,
    event_interval: Option<u32>,
    #[cfg(feature = "net")]
    events: Option<usize>,
    #[cfg(feature = "net")]
    busy_events: Option<usize>,
    max_blocking: Option<usize>,
    independent: bool,
    #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
    alt_timer: bool,
    #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
    eager: bool,
    #[cfg(feature = "test-util")]
    paused: Option<bool>,
}

/// Configure a worker pool. By default it has four workers per available CPU,
/// one owner per CPU, and three parked reserves per owner.
#[derive(Debug, Clone)]
pub struct Builder {
    threads: Threads,
    inbox_interval: u32,
    current_thread: bool,
    fifo_only: bool,
    budget: Option<usize>,
    workers: Option<usize>,
    multiplier: usize,
    busy: Option<usize>,
    stall: Duration,
    interval: Duration,
    delay: Duration,
    cooldown: Duration,
    overload: usize,
    block_on_batching: bool,
    peer_recovery: bool,
    #[cfg(feature = "rt")]
    drivers: Drivers,
    #[cfg(feature = "rt")]
    io_batching: bool,
}

impl Default for Builder {
    fn default() -> Self {
        Self::new_multi_thread()
    }
}

impl Builder {
    /// Run Unslow tasks on callers of [`Runtime::block_on`].
    ///
    /// No worker or coordinator threads are started. Pool sizing settings
    /// have no effect. Between calls, spawned tasks stay queued or suspended.
    /// Enabled I/O and timers run on the caller by default. With the Tokio
    /// feature, `separate_driver(true)` can keep them running between calls.
    ///
    /// ```
    /// let rt = unslow::Builder::new_current_thread().build()?;
    /// let caller = std::thread::current().id();
    /// let task = rt.spawn(async { std::thread::current().id() });
    /// assert_eq!(rt.block_on(task).unwrap(), caller);
    /// # Ok::<(), std::io::Error>(())
    /// ```
    pub fn new_current_thread() -> Self {
        Self {
            current_thread: true,
            ..Self::new_multi_thread()
        }
    }

    /// Create a builder without an I/O driver.
    pub fn new_multi_thread() -> Self {
        Self {
            current_thread: false,
            threads: Threads::default(),
            inbox_interval: 16,
            fifo_only: false,
            peer_recovery: true,
            budget: None,
            workers: None,
            multiplier: 4,
            busy: None,
            stall: Duration::from_micros(500),
            interval: Duration::from_micros(250),
            delay: Duration::from_micros(500),
            cooldown: Duration::from_millis(1),
            overload: 32,
            block_on_batching: true,
            #[cfg(feature = "rt")]
            drivers: Drivers::default(),
            #[cfg(feature = "rt")]
            io_batching: false,
        }
    }

    /// Request an exact number of physical worker threads. By default all
    /// are active owners unless limited by `cpu_budget` or `busy_target`.
    #[track_caller]
    pub fn worker_threads(&mut self, n: usize) -> &mut Self {
        assert!(n > 0, "worker_threads must be non-zero");
        self.workers = Some(n);
        self
    }

    /// Put newly runnable tasks directly in FIFO order, bypassing the hot slot.
    pub fn disable_lifo_slot(&mut self) -> &mut Self {
        self.fifo_only = true;
        self
    }

    /// Set the stock driver's event interval. The owner queues have a
    /// separate fairness policy and the coordinator uses a wall-clock interval.
    #[cfg(feature = "rt")]
    #[track_caller]
    pub fn event_interval(&mut self, n: u32) -> &mut Self {
        assert!(n > 0, "event_interval must be non-zero");
        self.drivers.event_interval = Some(n);
        self
    }

    /// Maximum number of socket events per driver tick.
    #[cfg(feature = "net")]
    #[track_caller]
    pub fn max_io_events_per_tick(&mut self, n: usize) -> &mut Self {
        assert!(n > 0, "max_io_events_per_tick must be non-zero");
        self.drivers.events = Some(n);
        self
    }

    /// Maximum number of socket events on busy driver turns.
    #[cfg(feature = "net")]
    #[track_caller]
    pub fn max_io_events_per_busy_tick(&mut self, n: usize) -> &mut Self {
        assert!(n > 0, "max_io_events_per_busy_tick must be non-zero");
        self.drivers.busy_events = Some(n);
        self
    }

    /// Bound simultaneous closures on the blocking pool. Explicit
    /// `block_in_place` replacements do not use this pool.
    #[cfg(feature = "rt")]
    #[track_caller]
    pub fn max_blocking_threads(&mut self, n: usize) -> &mut Self {
        assert!(n > 0, "max_blocking_threads must be non-zero");
        self.drivers.max_blocking = Some(n);
        self
    }

    /// Limit normal polling concurrency, independently of the thread count.
    /// This is a scheduling target, not OS affinity or a hard CPU quota.
    pub fn cpu_budget(&mut self, n: usize) -> &mut Self {
        self.budget = Some(n);
        self
    }

    /// Set physical workers per budgeted CPU, overriding `worker_threads`.
    /// Extra workers wait for evidence of a stall.
    pub fn threads_per_cpu(&mut self, factor: usize) -> &mut Self {
        self.multiplier = factor;
        self.workers = None;
        self
    }

    /// Target this percentage (1..=100) of physical workers as queue owners,
    /// rounded up, capped at the CPU budget. The default uses the full budget.
    pub fn busy_target(&mut self, percent: usize) -> &mut Self {
        self.busy = Some(percent);
        self
    }

    /// Minimum time with no dequeue progress during a poll before rescue.
    pub fn stall_threshold(&mut self, duration: Duration) -> &mut Self {
        self.stall = duration;
        self
    }

    /// Sample interval while work is active. Idle workers always park.
    pub fn check_interval(&mut self, duration: Duration) -> &mut Self {
        self.interval = duration;
        self
    }

    /// Oldest queued age permitting a split when at least two items wait.
    pub fn queue_delay(&mut self, duration: Duration) -> &mut Self {
        self.delay = duration;
        self
    }

    /// Let a sender bring a displaced peer to its otherwise empty queue.
    /// Requires at least eight reciprocal wakes after parking, cumulative
    /// time waiting for dispatch of at least [`Self::queue_delay`] and an
    /// expired transfer cooldown. Enabled by default. Has no effect with
    /// only one owner.
    ///
    /// Consider disabling this if a pair switches to synchronous replies.
    /// Blocking on the next reply can then require another stall rescue.
    /// A running poll cannot be preempted.
    pub fn peer_recovery(&mut self, enabled: bool) -> &mut Self {
        self.peer_recovery = enabled;
        self
    }

    /// Depth permitting a split without waiting for the delay threshold.
    pub fn overload_threshold(&mut self, depth: usize) -> &mut Self {
        self.overload = depth;
        self
    }

    /// Group tasks submitted directly by a pool's `block_on` caller.
    ///
    /// Enabled by default. A root poll issuing at least the overload
    /// threshold can place subsequent spawns in groups on the same owner.
    /// The next poll inherits that hint. Grouping can save CPU for many
    /// small tasks. For independent, expensive tasks, pass `false` to keep
    /// taking round-robin owner tickets even in a burst.
    ///
    /// Each spawn is published immediately. This option leaves nested
    /// spawns, submissions outside the runtime and balancing unchanged.
    /// A task can still move before its first poll.
    ///
    /// ```
    /// let rt = unslow::Builder::new_multi_thread()
    ///     .worker_threads(4)
    ///     .overload_threshold(16)
    ///     .block_on_batching(false)
    ///     .build()?;
    /// # drop(rt);
    /// # Ok::<(), std::io::Error>(())
    /// ```
    pub fn block_on_batching(&mut self, enabled: bool) -> &mut Self {
        self.block_on_batching = enabled;
        self
    }

    /// Cooldown for rebalancing previously moved work. A wide producer may
    /// send several batches during a lease. A parked sender may receive a
    /// fresh group of siblings during its cooldown.
    ///
    /// A confirmed stall can trigger a further transfer in the same
    /// direction after the shorter of this duration and [`Self::stall_threshold`].
    /// A reserve taking over its own queue preserves the existing cooldown.
    pub fn cooldown(&mut self, duration: Duration) -> &mut Self {
        self.cooldown = duration;
        self
    }

    /// Enable each compiled driver. `net` supplies socket readiness and
    /// `time` supplies timers. The original `tokio` feature includes both.
    pub fn enable_all(&mut self) -> &mut Self {
        #[cfg(feature = "net")]
        self.enable_io();
        #[cfg(feature = "time")]
        self.enable_time();
        self
    }

    /// Enable Tokio socket readiness. Timers require `enable_time` too.
    #[cfg(feature = "net")]
    pub fn enable_io(&mut self) -> &mut Self {
        self.drivers.io = true;
        self
    }

    /// Enable Tokio timers. Socket readiness requires `enable_io` too.
    #[cfg(feature = "time")]
    pub fn enable_time(&mut self) -> &mut Self {
        self.drivers.time = true;
        self
    }

    /// Use Tokio's alternative timer on a dedicated one-worker Tokio
    /// runtime. Only the driver and direct Tokio calls run there. A
    /// current-thread runtime uses the ordinary timer, as in Tokio.
    #[cfg(all(feature = "rt-multi-thread", feature = "time", tokio_unstable))]
    pub fn enable_alt_timer(&mut self) -> &mut Self {
        self.drivers.alt_timer = !self.current_thread;
        self.enable_time()
    }

    /// Keep a driver available independently of a worker polling user code.
    /// Unslow pools already separate the reactor. The option is also passed
    /// to Tokio for the optional multi-threaded timer driver.
    #[cfg(all(feature = "rt-multi-thread", feature = "time", tokio_unstable))]
    pub fn enable_eager_driver_handoff(&mut self) -> &mut Self {
        self.drivers.eager = !self.current_thread;
        self
    }

    /// Give a current-thread runtime a separate reactor thread. This lets
    /// timers and sockets progress even if only `Handle::block_on` is active.
    /// Requires an enabled driver. Pool runtimes always use a separate reactor.
    #[cfg(feature = "rt")]
    pub fn separate_driver(&mut self, separate: bool) -> &mut Self {
        self.drivers.independent = separate;
        self
    }

    /// Let a single owner drain a busy readiness queue between driver waits.
    ///
    /// Off by default. Has an effect only with I/O enabled and one queue
    /// owner. Workers are notified immediately. When the driver itself wakes
    /// a task into a backlog of at least 24, it can request one 64 µs wait
    /// before reentering the reactor. This can reduce TCP wakeups but delay
    /// unrelated timers or I/O. OS scheduling can extend the wait.
    #[cfg(feature = "net")]
    pub fn io_batching(&mut self, enabled: bool) -> &mut Self {
        self.io_batching = enabled;
        self
    }

    fn config(&self) -> io::Result<Config> {
        let (cpu_budget, workers) = if self.current_thread {
            (1, 0)
        } else {
            let budget = self.budget.or(self.workers).unwrap_or_else(|| {
                thread::available_parallelism()
                    .map(usize::from)
                    .unwrap_or(1)
            });
            let workers = self
                .workers
                .or_else(|| budget.checked_mul(self.multiplier))
                .ok_or_else(|| io::Error::other("worker count overflow"))?;
            (budget, workers)
        };
        if (!self.current_thread && workers == 0)
            || cpu_budget == 0
            || workers > 4096
            || !matches!(self.busy, None | Some(1..=100))
            || self.interval.is_zero()
            || self.stall.is_zero()
            || self.delay.is_zero()
            || self.cooldown.is_zero()
            || self.overload < 2
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "require 1..=4096 workers, a positive budget, 1..=100% busy target, positive durations and overload depth >= 2",
            ));
        }
        let owners = if self.current_thread {
            1
        } else {
            cpu_budget.min((workers * self.busy.unwrap_or(100)).div_ceil(100))
        };
        Ok(Config {
            threads: self.threads.clone(),
            inbox_interval: self.inbox_interval,
            cpu_budget,
            workers,
            owners,
            stall: self.stall,
            interval: self.interval,
            delay: self.delay,
            cooldown: self.cooldown,
            overload: self.overload,
            block_on_batching: self.block_on_batching,
            peer_recovery: self.peer_recovery,
            #[cfg(feature = "rt")]
            max_blocking: self.drivers.max_blocking,
        })
    }

    /// Validate the settings and start the worker pool. On a thread creation
    /// error any workers already started are shut down.
    pub fn build(&self) -> io::Result<Runtime> {
        let config = self.config()?;
        #[cfg(all(feature = "rt", tokio_unstable))]
        assert!(
            !(self.drivers.independent && self.threads.shutdown_on_panic),
            "shutdown on panic requires a caller-driven clock"
        );
        #[cfg(feature = "test-util")]
        if self.drivers.paused == Some(true) {
            assert!(
                self.current_thread,
                "pausing time requires a current-thread runtime"
            );
            assert!(
                !self.drivers.independent,
                "pausing time requires a caller-driven clock"
            );
        }
        #[cfg(feature = "rt")]
        if self.current_thread && !self.drivers.independent {
            return self.build_clock(config);
        }
        #[cfg(feature = "rt")]
        let (core, driver) = Driver::start(config, self.drivers, self.io_batching)?;
        #[cfg(not(feature = "rt"))]
        let core = Core::new(config);
        if self.fifo_only {
            core.disable_hot_slot();
        }
        let mut runtime = Runtime {
            handle: Handle { core: core.clone() },
            threads: Vec::with_capacity(core.config.workers + 1),
            background: false,
            #[cfg(feature = "rt")]
            driver,
            #[cfg(feature = "rt")]
            clock: None,
        };
        for worker in 0..core.config.workers {
            let handle = runtime.handle.clone();
            let thread = core
                .config
                .threads
                .worker(format!("unslow-{worker}"))
                .spawn(move || {
                    let _guard = context::guard(&handle, Scope::Worker(worker));
                    handle.core.config.threads.run(|| handle.core.work(worker))
                })?;
            runtime.threads.push(thread);
        }
        if core.config.workers > 1 {
            runtime.threads.push(
                thread::Builder::new()
                    .name("unslow-coordinator".into())
                    .spawn(move || core.coordinate())?,
            );
        }
        Ok(runtime)
    }
}

/// The owner of a worker pool. Drop cancels pending work and waits for
/// in-flight polls to return. Drop from a pool thread detaches to avoid
/// waiting for itself. A blocking poll cannot be forcibly stopped.
pub struct Runtime {
    handle: Handle,
    threads: Vec<thread::JoinHandle<()>>,
    background: bool,
    #[cfg(feature = "rt")]
    driver: Option<Driver>,
    #[cfg(feature = "rt")]
    clock: Option<clock::Clock>,
}

// A borrowed Runtime exposes neither the interior of a running task nor
// partially updated queue state. Poll rights and entry guards unwind via
// RAII, and panicking futures are never polled again.
impl std::panic::RefUnwindSafe for Runtime {}
impl std::panic::UnwindSafe for Runtime {}

impl fmt::Debug for Runtime {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Runtime")
            .field("handle", &self.handle)
            .finish_non_exhaustive()
    }
}

impl Runtime {
    /// Start a default pool with all compiled-in drivers enabled.
    pub fn new() -> io::Result<Self> {
        Builder::new_multi_thread().enable_all().build()
    }

    /// Get a clonable submission handle.
    pub fn handle(&self) -> &Handle {
        &self.handle
    }

    /// Set the current runtime and its optional driver for this thread.
    /// Drop nested guards in reverse order. See [`Handle::enter`].
    ///
    /// ```
    /// let rt = unslow::Builder::new_multi_thread().worker_threads(1).build()?;
    /// let job = {
    ///     let _guard = rt.enter();
    ///     unslow::spawn(async { 42 })
    /// };
    /// assert_eq!(rt.block_on(job).unwrap(), 42);
    /// # Ok::<(), std::io::Error>(())
    /// ```
    pub fn enter(&self) -> EnterGuard<'_> {
        self.handle.enter()
    }

    /// Submit a blocking closure to the optional driver's blocking pool.
    #[cfg(feature = "rt")]
    pub fn spawn_blocking<F, R>(&self, f: F) -> JoinHandle<R>
    where
        F: FnOnce() -> R + Send + 'static,
        R: Send + 'static,
    {
        self.handle.spawn_blocking(f)
    }

    /// Spawn a future. See `Handle::spawn`.
    #[cfg_attr(all(feature = "rt", tokio_unstable), track_caller)]
    pub fn spawn<F>(&self, future: F) -> JoinHandle<F::Output>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        self.handle.spawn(future)
    }

    /// Run the root future on the caller with this runtime's context.
    ///
    /// On a current-thread runtime each caller polls its own root. One
    /// caller at a time drives spawned tasks as logical worker zero. Another
    /// caller can take over when it returns or unwinds. A blocking poll
    /// prevents other spawned tasks from making progress.
    pub fn block_on<F: Future>(&self, future: F) -> F::Output {
        #[cfg(feature = "rt")]
        if let Some(clock) = &self.clock {
            return clock.block_on(&self.handle, future);
        }
        if self.handle.core.config.workers == 0 {
            crate::scheduler::current_thread::block_on(&self.handle, future)
        } else {
            self.handle.block_on(future)
        }
    }

    /// Collect a snapshot of scheduler counters.
    pub fn metrics(&self) -> Metrics {
        self.handle.metrics()
    }

    /// Cancel queued work and wait up to `timeout` for workers to return.
    /// Pending future destructors still run synchronously. The timeout
    /// cannot interrupt a poll or a blocking closure.
    pub fn shutdown_timeout(self, timeout: Duration) {
        if timeout.is_zero() {
            return self.shutdown_background();
        }
        let started = std::time::Instant::now();
        {
            let _context = context::closing(&self.handle);
            self.handle.core.close();
        }
        // A blocking section or nested entry can hide the worker's TLS
        // identity. A reaper would still wait on its actual thread.
        let current = thread::current().id();
        if self.owns_thread(current) || self.handle.core.is_replacement(current) {
            return self.shutdown_background();
        }
        let (done, wait) = std::sync::mpsc::sync_channel(1);
        let _ = thread::Builder::new()
            .name("unslow-shutdown".into())
            .spawn(move || {
                drop(self);
                let _ = done.send(());
            });
        let _ = wait.recv_timeout(timeout.saturating_sub(started.elapsed()));
    }

    /// Cancel tasks without waiting for active worker threads to finish.
    /// Idle future destructors still run synchronously on the caller.
    pub fn shutdown_background(mut self) {
        self.background = true;
    }

    fn owns_thread(&self, id: thread::ThreadId) -> bool {
        #[cfg(feature = "rt")]
        if self.driver.as_ref().is_some_and(|d| d.owns_thread(id)) {
            return true;
        }
        self.threads.iter().any(|t| t.thread().id() == id)
    }
}

impl Drop for Runtime {
    fn drop(&mut self) {
        let current = thread::current().id();
        let background = self.background || self.owns_thread(current);
        {
            let _context = context::closing(&self.handle);
            self.handle.core.close();
        }
        let helpers = self.handle.core.take_replacements();
        let background = background || helpers.iter().any(|t| t.thread().id() == current);
        #[cfg(feature = "rt")]
        if let Some(clock) = self.clock.take() {
            clock.shutdown();
        }
        if !background {
            for thread in self.threads.drain(..).chain(helpers) {
                let _ = thread.join();
            }
        }
        #[cfg(feature = "rt")]
        if let Some(driver) = self.driver.take() {
            driver.shutdown(background);
        }
    }
}

/// A submission handle that does not prevent runtime shutdown.
#[derive(Clone)]
pub struct Handle {
    pub(crate) core: Arc<Core>,
}

impl fmt::Debug for Handle {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Handle").field("id", &self.id()).finish()
    }
}

impl Handle {
    /// Identity of the Unslow runtime, independent of its optional driver.
    pub fn id(&self) -> Id {
        self.core.id
    }

    /// Which scheduler drives tasks submitted through this handle.
    pub fn runtime_flavor(&self) -> RuntimeFlavor {
        if self.core.config.workers == 0 {
            RuntimeFlavor::CurrentThread
        } else {
            RuntimeFlavor::MultiThread
        }
    }
    /// Submit to the Tokio blocking pool created with either driver. The
    /// closure may use `unslow::spawn` to send work back to this executor.
    /// A runtime without I/O or timers creates this pool on first use.
    #[cfg(feature = "rt")]
    pub fn spawn_blocking<F, R>(&self, f: F) -> JoinHandle<R>
    where
        F: FnOnce() -> R + Send + 'static,
        R: Send + 'static,
    {
        let handle = self.clone();
        let fallback;
        let pool = if let Some(driver) = &self.core.driver {
            driver
        } else {
            let Some(blocking) = self.core.blocking_pool() else {
                return JoinHandle::rejected(f);
            };
            fallback = blocking;
            &fallback
        };
        JoinHandle::driver(pool.spawn_blocking(move || {
            let _guard = handle.enter();
            f()
        }))
    }
    /// Get the current runtime handle. Panics outside a runtime context.
    #[track_caller]
    pub fn current() -> Self {
        Self::try_current().expect("no current Unslow runtime")
    }

    /// Get the current handle on a worker, its driver or inside `block_on` or `enter`.
    pub fn try_current() -> Result<Self, TryCurrentError> {
        context::try_current()
    }

    /// Temporarily select this runtime for [`crate::spawn`] and enter its
    /// Tokio context if it has a driver. This lets synchronous code register
    /// a socket or create a timer. A runtime without a driver leaves any
    /// surrounding Tokio context alone.
    ///
    /// Keep the guard on this thread and drop nested guards in reverse order.
    /// Dropping them out of order panics. Entering another runtime from an
    /// Unslow worker does not permit blocking that worker with `block_on`.
    pub fn enter(&self) -> EnterGuard<'_> {
        context::guard(self, Scope::Synchronous)
    }

    /// Submit from any thread. A closed runtime returns a cancelled join.
    #[cfg_attr(all(feature = "rt", tokio_unstable), track_caller)]
    pub fn spawn<F>(&self, future: F) -> JoinHandle<F::Output>
    where
        F: Future + Send + 'static,
        F::Output: Send + 'static,
    {
        accepted_or_cancelled(self.core.submit(context::local_worker(&self.core), future))
    }

    /// Run a possibly borrowed future on this thread. Panics on workers,
    /// drivers and inside a current-thread [`Runtime::block_on`].
    ///
    /// This drives only the supplied future. On a current-thread runtime
    /// waiting for a spawned task needs a concurrent [`Runtime::block_on`].
    /// Current-thread I/O and timers also need a concurrent [`Runtime::block_on`]
    /// unless the builder requested a separate driver.
    pub fn block_on<F: Future>(&self, future: F) -> F::Output {
        context::root(self, future)
    }

    /// Collect a snapshot. Each owner is sampled independently. Getter
    /// methods on the returned value can also observe later work.
    pub fn metrics(&self) -> Metrics {
        let mut snapshot = self.core.metrics();
        snapshot.source = Some(self.clone());
        snapshot
    }
}

/// Cumulative counters plus current queue and task gauges. A move is counted
/// at dequeue on a different physical worker from the enqueue placement.
/// A displaced peer starts with its previous owner as the placement.
#[derive(Clone, Debug, Default)]
pub struct Metrics {
    // Queue-local accumulators never hold a reference back to the scheduler.
    pub(crate) source: Option<Handle>,
    /// Configured CPU budget.
    pub cpu_budget: usize,
    /// Physical workers, excluding coordinator and optional driver.
    pub worker_threads: usize,
    /// Independently active queues in normal operation.
    pub owners: usize,
    /// Current outstanding tasks, including suspended futures.
    pub live: usize,
    /// Current queued items.
    pub queued: usize,
    /// Workers currently processing a task, including blocked polls.
    pub in_poll: usize,
    /// Parkable extra threads created on demand for explicit blocking sections.
    pub replacement_threads: usize,
    /// Total accepted tasks.
    pub spawns: u64,
    /// Tasks submitted from workers of this runtime.
    pub nested_spawns: u64,
    /// Runnable dequeues, including cancellation processing.
    pub polls: u64,
    /// Largest observed depth of one queue.
    pub max_queue: usize,
    /// Idle-to-active transitions.
    pub activations: u64,
    /// Entries into a worker condition wait.
    pub parks: u64,
    /// Requested driver waits to let a single owner drain a readiness batch.
    pub io_waits: u64,
    /// Active coordinator samples.
    pub coordinator_checks: u64,
    /// Cross-queue transfers, each of up to 256 tasks.
    pub batches: u64,
    /// Whole-queue takeovers by a parked reserve.
    pub handoffs: u64,
    /// Items moved due to queue depth.
    pub overload_moves: u64,
    /// Items moved due to queue age.
    pub delay_moves: u64,
    /// Items rescued from a stalled driver.
    pub stall_moves: u64,
    /// Subset of [`Self::delay_moves`] from reciprocal wakeups of displaced
    /// tasks. Counted at dequeue. Already included in [`Self::moves`].
    pub peer_moves: u64,
}

impl Metrics {
    /// Scheduler workers including reserves, or one logical worker for a
    /// current-thread runtime. Excludes the coordinator, I/O and blocking pools.
    pub fn num_workers(&self) -> usize {
        self.worker_threads.max(1)
    }

    /// Total dequeues away from original placement.
    pub fn moves(&self) -> u64 {
        self.overload_moves + self.delay_moves + self.stall_moves
    }
}

/// Live scheduler metrics with public snapshot fields.
pub type RuntimeMetrics = Metrics;

#[cfg(feature = "rt")]
enum Driver {
    Dedicated {
        stop: tokio::sync::oneshot::Sender<()>,
        thread: thread::JoinHandle<()>,
    },
    #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
    Alternative(Box<tokio::runtime::Runtime>),
}

#[cfg(feature = "rt")]
impl Drivers {
    fn apply(self, builder: &mut tokio::runtime::Builder) {
        if let Some(interval) = self.event_interval {
            builder.event_interval(interval);
        }
        #[cfg(feature = "net")]
        if let Some(n) = self.events {
            builder.max_io_events_per_tick(n);
        }
        #[cfg(feature = "net")]
        if let Some(n) = self.busy_events {
            builder.max_io_events_per_busy_tick(n);
        }
        if let Some(n) = self.max_blocking {
            builder.max_blocking_threads(n);
        }
        #[cfg(feature = "net")]
        if self.io {
            builder.enable_io();
        }
        #[cfg(feature = "time")]
        if self.time {
            builder.enable_time();
        }
        #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
        if self.eager {
            builder.enable_eager_driver_handoff();
        }
    }
}

#[cfg(feature = "rt")]
impl Driver {
    fn owns_thread(&self, id: thread::ThreadId) -> bool {
        match self {
            Self::Dedicated { thread, .. } => thread.thread().id() == id,
            #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
            Self::Alternative(rt) => rt.metrics().worker_thread_id(0) == Some(id),
        }
    }

    fn shutdown(self, background: bool) {
        match self {
            Self::Dedicated { stop, thread } => {
                let _ = stop.send(());
                if !background {
                    let _ = thread.join();
                }
            }
            #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
            // A normal external drop must also drain the alternate wheels.
            // A stock poll or blocking task must never join its own pool.
            Self::Alternative(rt) => {
                if background || tokio::runtime::Handle::try_current().is_ok() {
                    rt.shutdown_background();
                } else {
                    drop(rt);
                }
            }
        }
    }

    fn start(
        config: Config,
        drivers: Drivers,
        batching: bool,
    ) -> io::Result<(Arc<Core>, Option<Self>)> {
        #[cfg(all(tokio_unstable, feature = "rt-multi-thread", feature = "time"))]
        if drivers.alt_timer {
            if batching {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "the alternative timer does not support I/O batching",
                ));
            }
            let mut builder = tokio::runtime::Builder::new_multi_thread();
            builder
                .worker_threads(1)
                .thread_name("unslow-alt-io")
                .enable_alt_timer();
            drivers.apply(&mut builder);
            config.threads.blocking(&mut builder);
            let target = context::bridge_driver(&mut builder);
            let rt = builder.build()?;
            let core = Core::new(config, Some(rt.handle().clone()));
            target.set(Arc::downgrade(&core)).unwrap();
            return Ok((core, Some(Self::Alternative(Box::new(rt)))));
        }
        // Full interoperability includes a real Tokio context for cooperative
        // channel budgets and stock dependencies even with I/O and time off.
        // File and stdio operations also submit blocking work through that
        // context even when the application never uses sockets or timers.
        let need_context = cfg!(any(feature = "fs", feature = "io-std", feature = "full"));
        #[cfg(tokio_unstable)]
        let need_context =
            need_context || config.threads.seed.is_some() || config.threads.inspection.enabled();
        if !drivers.io && !drivers.time && !need_context {
            return Ok((Core::new(config, None), None));
        }
        let (ready, receive) = std::sync::mpsc::sync_channel(1);
        let (stop, stopped) = tokio::sync::oneshot::channel();
        let thread = thread::Builder::new()
            .name("unslow-io".into())
            .spawn(move || {
                let mut builder = tokio::runtime::Builder::new_current_thread();
                drivers.apply(&mut builder);
                config.threads.blocking(&mut builder);
                let gate = (drivers.io && batching && config.owners == 1)
                    .then(|| Arc::new(IoGate::default()));
                if let Some(gate) = gate.clone() {
                    builder.on_thread_park(move || gate.before_park());
                }
                match builder.build() {
                    Ok(rt) => {
                        let core = Core::new(config, Some(rt.handle().clone()));
                        if let Some(gate) = gate {
                            core.bind_io(gate);
                        }
                        // Frameworks may spawn a connection on the stock
                        // runtime. Keep its polls there while letting handler
                        // code submit application futures to this pool.
                        let handle = Handle { core: core.clone() };
                        let _guard = context::guard(&handle, Scope::Driver);
                        if ready.send(Ok(core)).is_ok() {
                            let _ = rt.block_on(stopped);
                        }
                        rt.shutdown_background();
                    }
                    Err(e) => {
                        let _ = ready.send(Err(e));
                    }
                }
            })?;
        let core = receive.recv().map_err(io::Error::other)??;
        Ok((core, Some(Self::Dedicated { stop, thread })))
    }
}
