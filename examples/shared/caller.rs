//! Same echo body as the pool cases. See experiments/caller for the separate
//! validator, which requires zero scheduler threads and one logical owner.
use super::{Settings, local, measure, stock};

pub(super) fn run(engine: &str, name: &str, s: Settings, interval: Option<u32>) {
    assert!(s.drivers(), "caller comparison requires echo");
    if engine == "tokio-ct" {
        let mut b = tokio::runtime::Builder::new_current_thread();
        if let Some(n) = interval {
            b.event_interval(n);
        }
        let rt = b.enable_all().build().unwrap();
        assert_eq!(rt.metrics().num_workers(), 1);
        #[cfg(all(tokio_unstable, target_has_atomic = "64"))]
        let sample = driver(rt.metrics());
        measure(
            engine,
            name,
            1,
            s,
            |s| rt.block_on(stock::run(s)),
            || {
                #[cfg(all(tokio_unstable, target_has_atomic = "64"))]
                sample();
                None
            },
        );
    } else {
        let mut b = unslow::Builder::new_current_thread();
        if let Some(n) = interval {
            b.event_interval(n);
        }
        let rt = b
            .enable_all()
            .separate_driver(engine == "unslow-separate")
            .build()
            .unwrap();
        assert_eq!(rt.metrics().num_workers(), 1);
        #[cfg(all(tokio_unstable, target_has_atomic = "64"))]
        let sample = {
            let _guard = rt.enter();
            driver(tokio::runtime::Handle::current().metrics())
        };
        measure(
            engine,
            name,
            1,
            s,
            |s| rt.block_on(local::run(s)),
            || {
                #[cfg(all(tokio_unstable, target_has_atomic = "64"))]
                sample();
                Some(rt.metrics())
            },
        );
    }
}

// Use a diagnostic build for these counters. Both samples are outside the
// measured region. A stock park is not an epoll_wait count.
#[cfg(all(tokio_unstable, target_has_atomic = "64"))]
fn driver(metrics: tokio::runtime::RuntimeMetrics) -> impl Fn() {
    let previous = std::cell::Cell::new(None);
    move || {
        let now = (
            metrics.worker_poll_count(0),
            metrics.worker_park_count(0),
            metrics.remote_schedule_count(),
        );
        if let Some((polls, parks, remote)) = previous.replace(Some(now)) {
            eprintln!(
                "driver,{},{},{}",
                now.0 - polls,
                now.1 - parks,
                now.2 - remote
            );
        }
    }
}
