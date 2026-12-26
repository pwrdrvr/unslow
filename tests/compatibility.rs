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

#[test]
fn driver_services_timers_while_a_worker_is_blocked_with_a_backlog() {
    use std::sync::mpsc;
    use std::time::Duration;

    let limit = Duration::from_secs(3);
    let rt = unslow::Builder::new_multi_thread()
        .worker_threads(1)
        .io_batching(true)
        .enable_all()
        .build()
        .unwrap();
    let (address, listening) = mpsc::channel();
    let accept = rt.spawn(async move {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        address.send(listener.local_addr().unwrap()).unwrap();
        listener.accept().await.unwrap();
        assert_eq!(unslow::worker_id(), Some(0));
    });
    let addr = listening.recv_timeout(limit).unwrap();
    let (entered, started) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let parent = rt.spawn(async move {
        let owner = std::thread::current().id();
        let mut children = Vec::new();
        for _ in 0..24 {
            children.push(unslow::spawn(async move {
                tokio::time::sleep(Duration::from_millis(1)).await;
                assert_eq!(Some(0), unslow::worker_id());
                assert_eq!(std::thread::current().id(), owner);
            }));
        }
        entered.send(()).unwrap();
        hold.recv_timeout(limit * 2).unwrap();
        for child in children {
            child.await.unwrap();
        }
    });
    started.recv_timeout(limit).unwrap();
    // The readiness wake pushes one more task from the reactor itself.
    // It may defer the next wait, but the worker cannot signal a drain.
    let _client = std::net::TcpStream::connect_timeout(&addr, limit).unwrap();
    let deadline = std::time::Instant::now() + limit;
    while rt.metrics().queued < 25 {
        assert!(std::time::Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(1));
    }
    let (tx, rx) = mpsc::channel();
    std::thread::scope(|scope| {
        scope.spawn(|| {
            rt.block_on(async {
                for _ in 0..3 {
                    tokio::time::sleep(Duration::from_millis(1)).await;
                }
                tx.send(()).unwrap();
            });
        });
        let progress = rx.recv_timeout(limit);
        let blocked = rt.metrics();
        release.send(()).unwrap();
        progress.expect("the driver waited for a blocked poll");
        assert_eq!((blocked.in_poll, blocked.queued), (1, 25));
        assert!(blocked.io_waits <= 1);
    });
    unslow::block_on(parent).unwrap();
    unslow::block_on(accept).unwrap();
    assert_eq!(rt.metrics().live, 0);
}

#[test]
fn readiness_keeps_both_socket_endpoints_on_the_single_worker() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::{TcpListener, TcpStream};

    let rt = unslow::Builder::new_multi_thread()
        .worker_threads(1)
        .io_batching(true)
        .enable_all()
        .build()
        .unwrap();
    rt.block_on(async {
        let mut clients = Vec::new();
        for i in 0..32 {
            clients.push(unslow::spawn(async move {
                let owner = std::thread::current().id();
                let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
                let addr = listener.local_addr().unwrap();
                let server = unslow::spawn(async move {
                    let (mut stream, _) = listener.accept().await.unwrap();
                    for _ in 0..32 {
                        let value = stream.read_u32().await.unwrap();
                        assert_eq!(std::thread::current().id(), owner);
                        stream.write_u32(value + 1).await.unwrap();
                    }
                });
                let mut stream = TcpStream::connect(addr).await.unwrap();
                for j in 0..32 {
                    stream.write_u32(i + j).await.unwrap();
                    assert_eq!(stream.read_u32().await.unwrap(), i + j + 1);
                    assert_eq!(std::thread::current().id(), owner);
                    assert_eq!(unslow::worker_id(), Some(0));
                }
                server.await.unwrap();
            }));
        }
        for client in clients {
            client.await.unwrap();
        }
    });
}
