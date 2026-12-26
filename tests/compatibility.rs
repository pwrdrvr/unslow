#![cfg(feature = "tokio")]

mod stock {
    include!("../examples/shared/round_trip.rs");
}

mod local {
    use unslow as tokio;
    include!("../examples/shared/round_trip.rs");

    #[test]
    fn num_workers_includes_reserves_but_excludes_the_driver() {
        let workers = 4;
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(workers)
            .cpu_budget(1)
            .enable_all()
            .build()
            .unwrap();
        assert_eq!(rt.metrics().num_workers(), workers);
        assert_eq!(rt.metrics().owners, 1);
    }
}

#[test]
fn identical_async_tcp_and_timer_body() {
    let expected = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap()
        .block_on(stock::round_trip());
    let rt = unslow::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap();
    assert_eq!(rt.block_on(local::round_trip()), expected);
    assert_eq!(expected, 42);
    let stats = rt.metrics();
    assert_eq!(stats.spawns, 3);
    assert_eq!(stats.nested_spawns, 1);
    assert_eq!(stats.live, 0);
}

#[test]
fn stock_spawn_does_not_route_through_the_facade() {
    let rt = unslow::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let result = rt.block_on(async {
        let on_worker = unslow::spawn(async { unslow::worker_id() });
        let on_driver = tokio::spawn(async { unslow::worker_id() });
        (on_worker.await.unwrap(), on_driver.await.unwrap())
    });
    assert_eq!(result, (Some(0), None));
    assert_eq!(rt.metrics().spawns, 1);
}

#[test]
fn abort_timer_and_await_join_across_runtimes() {
    let rt = unslow::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let other = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    let (tx, rx) = tokio::sync::oneshot::channel();
    let task = rt.spawn(async move {
        tx.send(()).unwrap();
        tokio::time::sleep(std::time::Duration::from_secs(60)).await;
    });
    other.block_on(async {
        rx.await.unwrap();
        task.abort();
        assert!(task.await.unwrap_err().is_cancelled());
    });
}
