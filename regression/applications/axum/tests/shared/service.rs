use super::super::{LIMIT, Place, observe, request};
use super::{OWNER, runtime as tokio};
use axum::{Router, extract::State, routing::get};
use std::sync::mpsc;
use std::time::Duration;
use tokio::net::TcpListener;
use tokio::runtime::{Builder, Handle};
use tokio::sync::oneshot;

#[derive(Clone)]
struct App {
    explicit: Option<Handle>,
    result: mpsc::Sender<[Place; 3]>,
}

async fn handler(State(app): State<App>) -> String {
    let connection = observe();
    let job = async {
        let first = observe();
        let second = tokio::spawn(async {
            tokio::task::yield_now().await;
            tokio::time::sleep(Duration::from_millis(1)).await;
            (observe(), 21)
        })
        .await
        .unwrap();
        (first, second)
    };
    let join = match app.explicit {
        Some(handle) => handle.spawn(job),
        None => tokio::spawn(job),
    };
    let (first, (second, value)) = join.await.unwrap();
    app.result.send([connection, first, second]).unwrap();
    (value * 2).to_string()
}

fn check(workers: usize, explicit: bool) {
    let rt = Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .unwrap();
    let (result, traces) = mpsc::channel();
    let app = Router::new().route("/", get(handler)).with_state(App {
        explicit: explicit.then(|| rt.handle().clone()),
        result,
    });
    let listener = rt.block_on(TcpListener::bind("127.0.0.1:0")).unwrap();
    let addr = listener.local_addr().unwrap();
    let driver = rt.block_on(async { ::tokio::spawn(async { observe() }).await.unwrap() });
    let (stop, stopped) = oneshot::channel();
    let (done, finished) = mpsc::channel();
    let server = rt.spawn(async move {
        let outcome = axum::serve(listener, app)
            .with_graceful_shutdown(async move {
                let _ = stopped.await;
            })
            .await;
        done.send(()).unwrap();
        outcome
    });
    let response = request(addr);
    stop.send(()).unwrap();
    finished.recv_timeout(LIMIT).unwrap();
    rt.block_on(server).unwrap().unwrap();
    assert!(
        response.starts_with("HTTP/1.1 200 "),
        "HTTP reply {response:?}"
    );
    assert_eq!(response.split_once("\r\n\r\n").unwrap().1, "42");
    let [connection, first, second] = traces.recv_timeout(LIMIT).unwrap();
    assert!(traces.try_recv().is_err());
    assert_eq!(connection.worker, None);
    assert_eq!(driver.worker, None);
    assert_eq!(connection.driver, driver.driver);
    if OWNER {
        // One stock current-thread driver polls all Axum connections.
        assert_eq!(connection.thread, driver.thread);
    }
    for place in [first, second] {
        assert_eq!(place.driver, driver.driver);
        assert_eq!(place.worker.is_some(), OWNER);
        if OWNER {
            assert!(place.worker.unwrap() < workers);
            assert_ne!(place.thread, driver.thread);
        }
    }
}

#[test]
fn application_spawn() {
    for workers in [1, 4] {
        check(workers, false);
    }
}

#[test]
fn explicit_handle() {
    for workers in [1, 4] {
        check(workers, true);
    }
}
