//! Optional inspection of Unslow tasks under `--cfg tokio_unstable`.
//! The callback path is absent from ordinary builds.

use super::{Builder, Metrics};
use crate::{task, worker_id};
use std::fmt;
use std::panic::Location;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::time::{Duration, Instant};

pub use tokio::runtime::{
    HistogramConfiguration, HistogramScale, InvalidHistogramConfiguration, LogHistogram,
    LogHistogramBuilder,
};

type Callback = Arc<dyn Fn(&TaskMeta<'_>) + Send + Sync>;

/// Information about an Unslow task. Callbacks run without scheduler locks.
#[derive(Clone, Copy, Debug)]
pub struct TaskMeta<'a> {
    id: task::Id,
    source: &'a Location<'static>,
}

impl TaskMeta<'_> {
    /// The same identity returned from the join and abort handles.
    pub fn id(&self) -> task::Id {
        self.id
    }
    /// Location at which the task was spawned.
    pub fn spawned_at(&self) -> &Location<'static> {
        self.source
    }
}

#[derive(Clone, Default)]
pub(crate) struct Hooks {
    spawn: Option<Callback>,
    terminate: Option<Callback>,
    before: Option<Callback>,
    after: Option<Callback>,
}

impl fmt::Debug for Hooks {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Hooks").finish_non_exhaustive()
    }
}

#[derive(Default, Clone, Debug)]
pub(crate) struct Inspection {
    pub(crate) hooks: Option<Arc<Hooks>>,
    histogram: bool,
    config: Option<HistogramConfiguration>,
    scale: Option<HistogramScale>,
    resolution: Option<Duration>,
    buckets: Option<usize>,
}

impl Builder {
    fn hooks(&mut self) -> &mut Hooks {
        Arc::make_mut(
            self.threads
                .inspection
                .hooks
                .get_or_insert_with(Default::default),
        )
    }
    /// Called synchronously before publishing an ordinary Unslow task.
    /// A concurrent shutdown can still cancel it. Driver jobs are excluded.
    pub fn on_task_spawn(
        &mut self,
        f: impl Fn(&TaskMeta<'_>) + Send + Sync + 'static,
    ) -> &mut Self {
        self.hooks().spawn = Some(Arc::new(f));
        self
    }
    /// Called once when an observed task finishes, panics or is cancelled.
    pub fn on_task_terminate(
        &mut self,
        f: impl Fn(&TaskMeta<'_>) + Send + Sync + 'static,
    ) -> &mut Self {
        self.hooks().terminate = Some(Arc::new(f));
        self
    }
    /// Called on the executing worker before each poll.
    pub fn on_before_task_poll(
        &mut self,
        f: impl Fn(&TaskMeta<'_>) + Send + Sync + 'static,
    ) -> &mut Self {
        self.hooks().before = Some(Arc::new(f));
        self
    }
    /// Called after a poll, including a poll that unwinds.
    pub fn on_after_task_poll(
        &mut self,
        f: impl Fn(&TaskMeta<'_>) + Send + Sync + 'static,
    ) -> &mut Self {
        self.hooks().after = Some(Arc::new(f));
        self
    }
    /// Record per-worker Unslow poll durations. Each measured poll requires
    /// two clock reads and a counter update. Off by default.
    pub fn enable_metrics_poll_time_histogram(&mut self) -> &mut Self {
        self.threads.inspection.histogram = true;
        self
    }
    /// Select the buckets for the opt-in poll histogram.
    pub fn metrics_poll_time_histogram_configuration(
        &mut self,
        c: HistogramConfiguration,
    ) -> &mut Self {
        let h = &mut self.threads.inspection;
        h.config = Some(c);
        h.scale = None;
        h.resolution = None;
        h.buckets = None;
        self
    }
    /// Select the legacy histogram scale.
    pub fn metrics_poll_count_histogram_scale(&mut self, v: HistogramScale) -> &mut Self {
        self.threads.inspection.scale = Some(v);
        self
    }
    /// Select the legacy bucket resolution.
    pub fn metrics_poll_count_histogram_resolution(&mut self, v: Duration) -> &mut Self {
        self.threads.inspection.resolution = Some(v);
        self
    }
    /// Select the legacy bucket count.
    pub fn metrics_poll_count_histogram_buckets(&mut self, v: usize) -> &mut Self {
        self.threads.inspection.buckets = Some(v);
        self
    }
}

impl Inspection {
    pub(crate) fn enabled(&self) -> bool {
        self.histogram || self.hooks.is_some()
    }
    // Use the same range definitions as the selected Tokio dependency. The
    // counters themselves are independent and observe only Unslow polls.
    #[allow(deprecated)]
    pub(crate) fn configure(&self, b: &mut tokio::runtime::Builder) {
        if !self.histogram {
            return;
        }
        b.enable_metrics_poll_time_histogram();
        if let Some(c) = &self.config {
            b.metrics_poll_time_histogram_configuration(c.clone());
        }
        if let Some(s) = self.scale {
            b.metrics_poll_count_histogram_scale(s);
        }
        if let Some(d) = self.resolution {
            b.metrics_poll_count_histogram_resolution(d);
        }
        if let Some(n) = self.buckets {
            b.metrics_poll_count_histogram_buckets(n);
        }
    }
    pub(crate) fn bind(
        &self,
        driver: Option<&tokio::runtime::Handle>,
        workers: usize,
    ) -> Option<Arc<Recorder>> {
        if !self.enabled() {
            return None;
        }
        let histogram = self.histogram.then(|| {
            let metrics = driver.expect("missing histogram configuration").metrics();
            let buckets = metrics.poll_time_histogram_num_buckets();
            assert!(buckets > 0);
            let ranges = (0..buckets)
                .map(|i| metrics.poll_time_histogram_bucket_range(i))
                .collect();
            let counts = (0..workers.max(1))
                .map(|_| (0..buckets).map(|_| AtomicU64::new(0)).collect())
                .collect();
            Histogram { ranges, counts }
        });
        Some(Arc::new(Recorder {
            hooks: self.hooks.clone(),
            histogram,
        }))
    }
}

struct Histogram {
    ranges: Vec<std::ops::Range<Duration>>,
    counts: Vec<Vec<AtomicU64>>,
}

pub(crate) struct Recorder {
    hooks: Option<Arc<Hooks>>,
    histogram: Option<Histogram>,
}

pub(crate) struct Trace {
    recorder: Arc<Recorder>,
    meta: TaskMeta<'static>,
    terminated: std::sync::atomic::AtomicBool,
}

impl Trace {
    #[track_caller]
    pub(crate) fn start(
        recorder: &Arc<Recorder>,
        id: task::Id,
        source: &'static Location<'static>,
    ) -> Box<Self> {
        let trace = Box::new(Self {
            recorder: recorder.clone(),
            meta: TaskMeta { id, source },
            terminated: Default::default(),
        });
        trace.fire(|hooks| &hooks.spawn);
        trace
    }

    fn fire(&self, get: fn(&Hooks) -> &Option<Callback>) {
        if let Some(hooks) = &self.recorder.hooks
            && let Some(f) = get(hooks)
        {
            task::isolate(|| f(&self.meta));
        }
    }

    pub(crate) fn before(&self) -> Option<Instant> {
        self.fire(|h| &h.before);
        self.recorder.histogram.as_ref().map(|_| Instant::now())
    }

    pub(crate) fn after(&self, start: Option<Instant>) {
        if let Some(start) = start
            && let Some(hist) = &self.recorder.histogram
        {
            let elapsed = start.elapsed();
            let b = hist
                .ranges
                .partition_point(|range| range.end <= elapsed)
                .min(hist.ranges.len() - 1);
            hist.counts[worker_id().unwrap_or(0)][b].fetch_add(1, Relaxed);
        }
        self.fire(|h| &h.after);
    }

    pub(crate) fn terminate(&self) {
        if !self.terminated.swap(true, Relaxed) {
            self.fire(|h| &h.terminate);
        }
    }
}

impl Drop for Trace {
    fn drop(&mut self) {
        // The spawn callback can itself shut down the executor, in which
        // case this submission never reaches a queue.
        if !*self.terminated.get_mut() {
            self.terminate();
        }
    }
}

impl Metrics {
    fn histogram(&self) -> Option<&Histogram> {
        self.source
            .as_ref()?
            .core
            .recorder
            .as_ref()?
            .histogram
            .as_ref()
    }
    /// Whether Unslow polls have been timed since startup.
    pub fn poll_time_histogram_enabled(&self) -> bool {
        self.histogram().is_some()
    }
    /// Number of configured poll-duration buckets.
    pub fn poll_time_histogram_num_buckets(&self) -> usize {
        self.histogram().map_or(0, |h| h.ranges.len())
    }
    /// Poll duration range for one bucket.
    pub fn poll_time_histogram_bucket_range(&self, bucket: usize) -> std::ops::Range<Duration> {
        self.histogram()
            .map_or(Duration::ZERO..Duration::ZERO, |h| h.ranges[bucket].clone())
    }
    /// Recorded ordinary task polls. Replacements count against their lane.
    pub fn poll_time_histogram_bucket_count(&self, worker: usize, bucket: usize) -> u64 {
        self.histogram()
            .map_or(0, |h| h.counts[worker][bucket].load(Relaxed))
    }
    fn driver_metrics(&self) -> Option<tokio::runtime::RuntimeMetrics> {
        self.source.as_ref()?.core.stock_metrics()
    }
    /// Threads created by the Tokio blocking pool.
    pub fn num_blocking_threads(&self) -> usize {
        self.driver_metrics()
            .map_or(0, |d| d.num_blocking_threads())
    }
    /// Idle threads in the Tokio blocking pool.
    pub fn num_idle_blocking_threads(&self) -> usize {
        self.driver_metrics()
            .map_or(0, |d| d.num_idle_blocking_threads())
    }
    /// Closures waiting in the Tokio blocking pool.
    pub fn blocking_queue_depth(&self) -> usize {
        self.driver_metrics()
            .map_or(0, |d| d.blocking_queue_depth())
    }
    /// Descriptors registered with the Tokio driver.
    #[cfg(feature = "net")]
    pub fn io_driver_fd_registered_count(&self) -> u64 {
        self.driver_metrics()
            .map_or(0, |d| d.io_driver_fd_registered_count())
    }
    /// Descriptors deregistered from the Tokio driver.
    #[cfg(feature = "net")]
    pub fn io_driver_fd_deregistered_count(&self) -> u64 {
        self.driver_metrics()
            .map_or(0, |d| d.io_driver_fd_deregistered_count())
    }
    /// Cooperative budget exhaustions recorded in the driver runtime.
    /// Tokio can omit events outside its own scheduler workers.
    pub fn budget_forced_yield_count(&self) -> u64 {
        self.driver_metrics()
            .map_or(0, |d| d.budget_forced_yield_count())
    }
}
