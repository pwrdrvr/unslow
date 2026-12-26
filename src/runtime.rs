//! Runtime construction, submission, and observability.

pub use crate::context::EnterGuard;
use crate::context::{self, Scope};
use crate::scheduler::Core;
#[cfg(feature = "tokio")]
use crate::scheduler::IoGate;
use crate::task::{JoinHandle, accepted_or_cancelled};
use std::future::Future;
use std::io;
use std::sync::Arc;
use std::thread;
use std::time::Duration;

pub(crate) struct Config {
    pub cpu_budget: usize,
    pub workers: usize,
    pub owners: usize,
    pub stall: Duration,
    pub interval: Duration,
    pub delay: Duration,
    pub cooldown: Duration,
    pub overload: usize,
}

#[cfg(feature = "tokio")]
#[derive(Clone, Copy, Debug, Default)]
struct Drivers {
    io: bool,
    time: bool,
}

/// Configure a worker pool. By default it has four workers per available CPU,
/// one owner per CPU, and three parked reserves per owner.
#[derive(Debug, Clone)]
pub struct Builder {
    current_thread: bool,
    budget: Option<usize>,
    workers: Option<usize>,
    multiplier: usize,
    busy: Option<usize>,
    stall: Duration,
    interval: Duration,
    delay: Duration,
    cooldown: Duration,
    overload: usize,
    #[cfg(feature = "tokio")]
    drivers: Drivers,
    #[cfg(feature = "tokio")]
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
    /// Optional Tokio I/O and timers still use their separate driver thread.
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
            budget: None,
            workers: None,
            multiplier: 4,
            busy: None,
            stall: Duration::from_micros(500),
            interval: Duration::from_micros(250),
            delay: Duration::from_micros(500),
            cooldown: Duration::from_millis(1),
            overload: 32,
            #[cfg(feature = "tokio")]
            drivers: Drivers::default(),
            #[cfg(feature = "tokio")]
            io_batching: false,
        }
    }

    /// Request an exact number of physical worker threads. By default all
    /// are active owners unless limited by `cpu_budget` or `busy_target`.
    pub fn worker_threads(&mut self, n: usize) -> &mut Self {
        self.workers = Some(n);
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

    /// Depth permitting a split without waiting for the delay threshold.
    pub fn overload_threshold(&mut self, depth: usize) -> &mut Self {
        self.overload = depth;
        self
    }

    /// Cooldown for rebalancing previously moved work. A wide producer may
    /// send several batches during a lease. A parked sender may receive a
    /// fresh group of siblings during its cooldown.
    pub fn cooldown(&mut self, duration: Duration) -> &mut Self {
        self.cooldown = duration;
        self
    }

    /// Enable the separate Tokio I/O and time driver when compiled with
    /// feature `tokio`. Without the feature, there are no drivers to enable.
    pub fn enable_all(&mut self) -> &mut Self {
        #[cfg(feature = "tokio")]
        {
            self.enable_io().enable_time();
        }
        self
    }

    /// Enable Tokio socket readiness. Timers require `enable_time` too.
    #[cfg(feature = "tokio")]
    pub fn enable_io(&mut self) -> &mut Self {
        self.drivers.io = true;
        self
    }

    /// Enable Tokio timers. Socket readiness requires `enable_io` too.
    #[cfg(feature = "tokio")]
    pub fn enable_time(&mut self) -> &mut Self {
        self.drivers.time = true;
        self
    }

    /// Let a single owner drain a busy readiness queue between driver waits.
    ///
    /// Off by default. Has an effect only with I/O enabled and one queue
    /// owner. Workers are notified immediately. When the driver itself wakes
    /// a task into a backlog of at least 24, it can request one 64 µs wait
    /// before reentering the reactor. This can reduce TCP wakeups but delay
    /// unrelated timers or I/O. OS scheduling can extend the wait.
    #[cfg(feature = "tokio")]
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
            cpu_budget,
            workers,
            owners,
            stall: self.stall,
            interval: self.interval,
            delay: self.delay,
            cooldown: self.cooldown,
            overload: self.overload,
        })
    }

    /// Validate the settings and start the worker pool. On a thread creation
    /// error any workers already started are shut down.
    pub fn build(&self) -> io::Result<Runtime> {
        let config = self.config()?;
        #[cfg(feature = "tokio")]
        let (core, driver) = Driver::start(config, self.drivers, self.io_batching)?;
        #[cfg(not(feature = "tokio"))]
        let core = Core::new(config);
        let mut runtime = Runtime {
            handle: Handle { core: core.clone() },
            threads: Vec::with_capacity(core.config.workers + 1),
            background: false,
            #[cfg(feature = "tokio")]
            driver,
        };
        for worker in 0..core.config.workers {
            let handle = runtime.handle.clone();
            let thread = thread::Builder::new()
                .name(format!("unslow-{worker}"))
                .spawn(move || {
                    let _guard = context::guard(&handle, Scope::Worker(worker));
                    handle.core.work(worker)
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
    #[cfg(feature = "tokio")]
    driver: Option<Driver>,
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
    #[cfg(feature = "tokio")]
    pub fn spawn_blocking<F, R>(&self, f: F) -> tokio::task::JoinHandle<R>
    where
        F: FnOnce() -> R + Send + 'static,
        R: Send + 'static,
    {
        self.handle.spawn_blocking(f)
    }

    /// Spawn a future. See `Handle::spawn`.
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

    /// Cancel tasks without waiting for active worker threads to finish.
    /// Idle future destructors still run synchronously on the caller.
    pub fn shutdown_background(mut self) {
        self.background = true;
    }
}

impl Drop for Runtime {
    fn drop(&mut self) {
        let current = thread::current().id();
        let background = self.background || self.threads.iter().any(|t| t.thread().id() == current);
        #[cfg(feature = "tokio")]
        let background = background
            || self
                .driver
                .as_ref()
                .is_some_and(|d| d.thread.thread().id() == current);
        self.handle.core.close();
        if !background {
            for thread in self.threads.drain(..) {
                let _ = thread.join();
            }
        }
        #[cfg(feature = "tokio")]
        if let Some(driver) = self.driver.take() {
            let _ = driver.stop.send(());
            if !background {
                let _ = driver.thread.join();
            }
        }
    }
}

/// A submission handle that does not prevent runtime shutdown.
#[derive(Clone)]
pub struct Handle {
    pub(crate) core: Arc<Core>,
}

impl Handle {
    /// Submit to the Tokio blocking pool created with either driver. The
    /// closure may use `unslow::spawn` to send work back to this executor.
    /// Panics if this runtime was built without a driver.
    #[cfg(feature = "tokio")]
    pub fn spawn_blocking<F, R>(&self, f: F) -> tokio::task::JoinHandle<R>
    where
        F: FnOnce() -> R + Send + 'static,
        R: Send + 'static,
    {
        let handle = self.clone();
        self.core
            .driver
            .as_ref()
            .expect("spawn_blocking requires an enabled Tokio driver")
            .spawn_blocking(move || {
                let _guard = handle.enter();
                f()
            })
    }
    /// Get the current runtime handle. Panics outside a runtime context.
    pub fn current() -> Self {
        Self::try_current().expect("no current Unslow runtime")
    }

    /// Get the current handle on a worker, its driver or inside `block_on` or `enter`.
    pub fn try_current() -> Option<Self> {
        context::current()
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
    /// Unlike Tokio's current-thread runtime, enabled I/O and timers can
    /// progress independently on the dedicated driver.
    pub fn block_on<F: Future>(&self, future: F) -> F::Output {
        let _guard = context::guard(self, Scope::BlockOn);
        context::block_on(future)
    }

    /// Collect a snapshot. Each owner is sampled independently.
    pub fn metrics(&self) -> Metrics {
        self.core.metrics()
    }
}

/// Cumulative counters plus current queue and task gauges. A move is counted
/// at dequeue on a different physical worker from the enqueue placement.
#[derive(Clone, Debug, Default)]
pub struct Metrics {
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
}

impl Metrics {
    /// Number of scheduler worker threads, including parked reserves.
    /// Excludes the coordinator, I/O driver and blocking pool.
    pub fn num_workers(&self) -> usize {
        self.worker_threads
    }

    /// Total dequeues away from original placement.
    pub fn moves(&self) -> u64 {
        self.overload_moves + self.delay_moves + self.stall_moves
    }
}

#[cfg(feature = "tokio")]
struct Driver {
    stop: tokio::sync::oneshot::Sender<()>,
    thread: thread::JoinHandle<()>,
}

#[cfg(feature = "tokio")]
impl Driver {
    fn start(
        config: Config,
        drivers: Drivers,
        batching: bool,
    ) -> io::Result<(Arc<Core>, Option<Self>)> {
        if !drivers.io && !drivers.time {
            return Ok((Core::new(config, None), None));
        }
        let (ready, receive) = std::sync::mpsc::sync_channel(1);
        let (stop, stopped) = tokio::sync::oneshot::channel();
        let thread = thread::Builder::new()
            .name("unslow-io".into())
            .spawn(move || {
                let mut builder = tokio::runtime::Builder::new_current_thread();
                if drivers.io {
                    builder.enable_io();
                }
                if drivers.time {
                    builder.enable_time();
                }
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
        Ok((core, Some(Self { stop, thread })))
    }
}
