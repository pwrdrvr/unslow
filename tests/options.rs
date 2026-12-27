use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, mpsc};
use std::time::Duration;
use unslow::{Builder, Handle, spawn};

#[test]
fn park_callback_can_submit_and_recheck_without_waiting_for_a_second_edge() {
    let (send, recv) = mpsc::channel();
    let arm = AtomicBool::new(true);
    let starts = Arc::new(AtomicUsize::new(0));
    let stops = Arc::new(AtomicUsize::new(0));
    let enter = starts.clone();
    let exit = stops.clone();
    let rt = Builder::new_multi_thread()
        .name("first")
        .worker_threads(1)
        .on_thread_start(move || {
            enter.fetch_add(1, Ordering::Relaxed);
        })
        .on_thread_stop(move || {
            exit.fetch_add(1, Ordering::Relaxed);
        })
        .on_thread_park(move || {
            if arm.swap(false, Ordering::SeqCst) {
                // A metrics snapshot takes both the inbox and queue locks.
                let _stats = Handle::current().metrics();
                let send = send.clone();
                drop(spawn(async move {
                    send.send(Handle::current().name().unwrap().to_owned())
                        .unwrap();
                }));
            }
        })
        .build()
        .unwrap();
    assert_eq!(recv.recv_timeout(Duration::from_secs(3)).unwrap(), "first");
    drop(rt);
    assert_eq!(starts.load(Ordering::Relaxed), 1);
    assert_eq!(stops.load(Ordering::Relaxed), 1);
}

#[test]
fn wrap_enters_the_requested_runtime_per_poll_and_restores_the_caller() {
    let a = Builder::new_multi_thread()
        .worker_threads(1)
        .name("a")
        .build()
        .unwrap();
    let b = Builder::new_multi_thread()
        .worker_threads(1)
        .name("b")
        .build()
        .unwrap();
    a.block_on(async {
        assert_eq!(Handle::current().name(), Some("a"));
        let answer = b
            .wrap(async {
                assert_eq!(Handle::current().name(), Some("b"));
                unslow::yield_now().await;
                spawn(async { Handle::current().id() }).await.unwrap()
            })
            .await;
        assert_eq!(answer, b.handle().id());
        assert_eq!(Handle::current().name(), Some("a"));
    });
    assert!(Handle::try_current().unwrap_err().is_missing_context());
}

#[cfg(all(feature = "tokio", tokio_unstable))]
#[test]
fn observations_cover_owner_polls_without_holding_the_submission_context() {
    use std::collections::HashMap;
    use std::sync::Mutex;
    use unslow::runtime::HistogramConfiguration;
    let events = Arc::new(Mutex::new(HashMap::new()));
    let hook = |event| {
        let events = events.clone();
        move |meta: &unslow::runtime::TaskMeta<'_>| {
            let handle = Handle::current();
            let _ctx = handle.enter();
            let _stats = handle.metrics();
            events
                .lock()
                .unwrap()
                .entry(meta.id())
                .or_insert_with(Vec::new)
                .push((event, meta.spawned_at().file().to_owned()));
        }
    };
    let rt = Builder::new_current_thread()
        .enable_all()
        .on_task_spawn(hook('s'))
        .on_before_task_poll(hook('b'))
        .on_after_task_poll(hook('a'))
        .on_task_terminate(hook('t'))
        .enable_metrics_poll_time_histogram()
        .metrics_poll_time_histogram_configuration(HistogramConfiguration::linear(
            Duration::from_micros(15),
            12,
        ))
        .build()
        .unwrap();
    let id = rt.block_on(async {
        let job = spawn(async {
            unslow::yield_now().await;
        });
        let id = job.id();
        job.await.unwrap();
        id
    });
    let stats = rt.metrics();
    assert_eq!(stats.poll_time_histogram_num_buckets(), 12);
    assert_eq!(
        (0..12)
            .map(|b| stats.poll_time_histogram_bucket_count(0, b))
            .sum::<u64>(),
        2
    );
    let events = events.lock().unwrap();
    assert_eq!(events.len(), 1);
    assert_eq!(
        events[&id].iter().map(|(e, _)| *e).collect::<String>(),
        "sbabat"
    );
    assert!(events[&id].iter().all(|(_, path)| path == file!()));
}
