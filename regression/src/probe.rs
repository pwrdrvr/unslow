// Adapted from benches/examples/scheduler_probe.rs. See SOURCES.md and licenses/.
use super::deadlines;
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio::sync::mpsc;

#[derive(Default)]
struct Samples {
    ns: Vec<u64>,
    heavy: Vec<u64>,
    switches: usize,
    lane_ns: Vec<u64>,
}

// Keep the requester on a runtime worker. The block_on caller is external.
async fn actors(rounds: usize, hops: usize) -> Samples {
    let (mut tx, mut rx) = mpsc::channel::<u8>(1);
    let mut servers = Vec::new();
    for _ in 0..hops {
        let (input, mut inbox) = mpsc::channel(1);
        servers.push(tokio::spawn(async move {
            while let Some(token) = inbox.recv().await {
                tx.send(token).await.unwrap();
            }
        }));
        tx = input;
    }
    let mut samples = Samples::default();
    samples.ns.reserve(rounds);
    let mut last = std::thread::current().id();
    for _ in 0..rounds {
        let start = Instant::now();
        tx.send(1).await.unwrap();
        assert_eq!(rx.recv().await, Some(1));
        samples.ns.push(start.elapsed().as_nanos() as u64);
        let here = std::thread::current().id();
        samples.switches += usize::from(last != here);
        last = here;
    }
    drop(tx);
    for server in servers {
        server.await.unwrap();
    }
    samples
}

// Run independent channel chains concurrently, retaining per-lane
// completion times so a starved lane cannot hide in aggregate throughput.
async fn lanes(rounds: usize) -> Samples {
    let start = Instant::now();
    let mut joins = Vec::new();
    for _ in 0..8 {
        joins.push(tokio::spawn(async move {
            let samples = actors(rounds, 1).await;
            (samples, start.elapsed())
        }));
    }
    let mut s = Samples::default();
    for join in joins {
        let (lane, elapsed) = join.await.unwrap();
        s.ns.extend(lane.ns);
        s.switches += lane.switches;
        s.lane_ns.push(elapsed.as_nanos() as u64);
    }
    s
}

async fn echo<S>(mut clients: Vec<S>, peers: Vec<S>, rounds: usize) -> Samples
where
    S: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin + Send + 'static,
{
    let mut servers = Vec::new();
    for mut server in peers {
        servers.push(tokio::spawn(async move {
            for _ in 0..rounds {
                let byte = server.read_u8().await.unwrap();
                server.write_u8(byte).await.unwrap();
            }
        }));
    }
    let mut samples = Samples::default();
    samples.ns.reserve(rounds);
    for _ in 0..rounds {
        let start = Instant::now();
        for client in &mut clients {
            client.write_u8(42).await.unwrap();
        }
        for client in &mut clients {
            assert_eq!(client.read_u8().await.unwrap(), 42);
        }
        samples.ns.push(start.elapsed().as_nanos() as u64);
    }
    for server in servers {
        server.await.unwrap();
    }
    samples
}

async fn sockets(tcp: bool, rounds: usize) -> Samples {
    if tcp {
        use tokio::net::{TcpListener, TcpStream};
        let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
        let mut clients = Vec::new();
        let mut peers = Vec::new();
        for _ in 0..32 {
            let client = TcpStream::connect(listener.local_addr().unwrap())
                .await
                .unwrap();
            let (peer, _) = listener.accept().await.unwrap();
            client.set_nodelay(true).unwrap();
            peer.set_nodelay(true).unwrap();
            clients.push(client);
            peers.push(peer);
        }
        echo(clients, peers, rounds).await
    } else {
        #[cfg(unix)]
        {
            let (clients, peers) = (0..32).map(|_| UnixStream::pair().unwrap()).unzip();
            echo(clients, peers, rounds).await
        }
        #[cfg(windows)]
        panic!("uds requires Tokio UnixStream")
    }
}

// Fixed-rate external submissions compete with a continuously runnable
// relay. Record deadline lateness, including producer scheduling delay.
async fn inject(rounds: usize) -> Samples {
    let handle = tokio::runtime::Handle::current();
    let load = deadlines::background_ping();
    let (tx, mut rx) = mpsc::unbounded_channel();
    let producer = std::thread::spawn(move || {
        let start = Instant::now() + Duration::from_millis(5);
        for i in 0..rounds {
            let due = start + Duration::from_micros(i as u64 * 100);
            std::thread::sleep(due.saturating_duration_since(Instant::now()));
            let tx = tx.clone();
            drop(handle.spawn(async move {
                tx.send(due.elapsed().as_nanos() as u64).unwrap();
            }));
        }
    });
    let mut samples = Samples::default();
    while let Some(ns) = rx.recv().await {
        samples.ns.push(ns);
    }
    producer.join().unwrap();
    assert_eq!(samples.ns.len(), rounds);
    deadlines::stop_ping(load).await;
    samples
}

// Box each subtree in its own task. Each result depends on both
// children, exercising recursive fork/join and straggler propagation.
fn subtree(depth: u8) -> tokio::task::JoinHandle<usize> {
    tokio::spawn(async move {
        if depth == 0 {
            return 1;
        }
        let left = subtree(depth - 1);
        let right = subtree(depth - 1);
        left.await.unwrap() + right.await.unwrap()
    })
}

async fn groups(cancel: bool, rounds: usize) -> Samples {
    let mut samples = Samples::default();
    for _ in 0..rounds {
        let start = Instant::now();
        if cancel {
            let mut set = tokio::task::JoinSet::new();
            for _ in 0..32 {
                set.spawn(std::future::pending::<()>());
            }
            set.abort_all();
            for _ in 0..32 {
                assert!(set.join_next().await.unwrap().unwrap_err().is_cancelled());
            }
        } else {
            assert_eq!(subtree(4).await.unwrap(), 16);
        }
        samples.ns.push(start.elapsed().as_nanos() as u64);
    }
    samples
}

async fn waves(mode: &'static str, rounds: usize) -> Samples {
    let lock = std::sync::Arc::new(tokio::sync::Mutex::new(()));
    let mut samples = Samples::default();
    let mut tasks = Vec::new();
    for i in 0..rounds {
        let width = if mode == "burst" {
            std::thread::sleep(Duration::from_millis(2)); // external producer only
            [1, 8, 64, 256][i % 4]
        } else if mode == "dispatch" {
            // Let every worker park again, then submit one task from
            // outside the pool.
            std::thread::sleep(Duration::from_micros(200));
            1
        } else {
            match mode {
                "tiny" => [1, 2, 4, 8][i % 4],
                "four" => 4,
                "overflow" => 1024,
                "blocking" | "handoff" | "inline" => 8,
                _ => 64,
            }
        };
        let start = Instant::now();
        for j in 0..width {
            let heavy = mode == "cpu" || (mode == "mixed" && j % 8 == 0);
            let lock = (mode == "mutex").then(|| lock.clone());
            tasks.push(tokio::spawn(async move {
                if let Some(lock) = lock {
                    let _guard = lock.lock().await;
                    tokio::task::yield_now().await;
                }
                match mode {
                    "selfwake" => {
                        let mut remaining = 8;
                        std::future::poll_fn(|cx| {
                            if remaining == 0 {
                                return std::task::Poll::Ready(());
                            }
                            remaining -= 1;
                            cx.waker().wake_by_ref();
                            std::task::Poll::Pending
                        })
                        .await;
                    }
                    "yield" => {
                        for _ in 0..8 {
                            tokio::task::yield_now().await;
                        }
                    }
                    "blocking" => tokio::task::spawn_blocking(|| {
                        std::thread::sleep(Duration::from_micros(100))
                    })
                    .await
                    .unwrap(),
                    "inline" => std::thread::sleep(Duration::from_micros(100)),
                    // Stock-only control. The harness rejects handoff on Unslow.
                    "handoff" => ::tokio::task::block_in_place(|| {
                        std::thread::sleep(Duration::from_micros(100))
                    }),
                    "timer" => {
                        tokio::time::sleep_until((start + Duration::from_millis(1)).into()).await
                    }
                    _ => {}
                }
                if heavy {
                    let mut x = std::hint::black_box(j as u64);
                    for _ in 0..30_000 {
                        x = x.wrapping_mul(0x9e3779b97f4a7c15).rotate_left(13);
                    }
                    std::hint::black_box(x);
                }
                (heavy, start.elapsed().as_nanos() as u64)
            }));
        }
        for task in tasks.drain(..) {
            let (heavy, ns) = task.await.unwrap();
            if heavy && mode == "mixed" {
                samples.heavy.push(ns);
            } else {
                samples.ns.push(ns);
            }
        }
    }
    samples
}

// A service tracking the earliest deadline among batches of pending
// requests. Each batch tightens the deadline in 1 ms steps, then
// removes the batch. No timeouts should fire in this microbenchmark.
async fn tighten(rounds: usize) -> Samples {
    let mut samples = Samples::default();
    samples.ns.reserve(rounds);
    let sleep = tokio::time::sleep(Duration::from_secs(60));
    tokio::pin!(sleep);
    for i in 0..rounds {
        let first = tokio::time::Instant::now() + Duration::from_secs(30);
        let start = Instant::now();
        for j in 0..64 {
            sleep.as_mut().reset(first - Duration::from_millis(j));
        }
        samples.ns.push(start.elapsed().as_nanos() as u64);
        assert_eq!(sleep.deadline(), first - Duration::from_millis(63));
        assert!(!sleep.is_elapsed());
        if i % 64 == 63 {
            tokio::task::yield_now().await;
        }
    }
    samples
}

// A ready channel with a timeout checked first. Polling the timer
// registers it, then taking the message drops the pending timer.
async fn watchdog(rounds: usize) -> Samples {
    let (tx, mut rx) = mpsc::channel(64);
    let mut samples = Samples::default();
    samples.ns.reserve(rounds);
    for i in 0..rounds {
        let start = Instant::now();
        for j in 0..64 {
            tx.try_send(i * 64 + j).unwrap();
        }
        for j in 0..64 {
            tokio::select! {
                biased;
                _ = tokio::time::sleep(Duration::from_secs(30)) => panic!("timeout"),
                value = rx.recv() => assert_eq!(value, Some(i * 64 + j)),
            }
        }
        samples.ns.push(start.elapsed().as_nanos() as u64);
    }
    samples
}

// A real deadline follows a burst of cancelled deadlines. Keep
// the waiting task outside the worker pool so the driver must wake it.
async fn earlier(rounds: usize) -> Samples {
    let mut samples = Samples::default();
    samples.ns.reserve(rounds);
    let start = tokio::time::Instant::now();
    for i in 1..=rounds {
        let due = start + Duration::from_millis(2 * i as u64);
        let far = due + Duration::from_secs(30);
        for j in 0..64 {
            let sleep = tokio::time::sleep_until(far);
            tokio::pin!(sleep);
            sleep.as_mut().reset(far - Duration::from_millis(j));
        }
        tokio::time::sleep_until(due).await;
        let now = tokio::time::Instant::now();
        assert!(now >= due);
        samples.ns.push((now - due).as_nanos() as u64);
    }
    samples
}

// Twelve independent connections each own an idle deadline. Use
// supplied monotone timestamps, the live clock, or a buffered channel
// and the live clock. Keep total work fixed as worker count changes.
async fn refresh(rounds: usize, live: bool, channel: bool) -> Samples {
    let mut jobs = Vec::new();
    let start = tokio::time::Instant::now();
    for _ in 0..12 {
        jobs.push(tokio::spawn(async move {
            let idle = Duration::from_secs(60);
            let sleep = tokio::time::sleep_until(start + idle);
            tokio::pin!(sleep);
            let (tx, mut rx) = mpsc::channel(64);
            let mut samples = Vec::with_capacity(rounds);
            for i in 0..rounds {
                let batch = Instant::now();
                if channel {
                    for j in 0..64 {
                        tx.try_send(i * 64 + j).unwrap();
                    }
                }
                for j in 0..64 {
                    if channel {
                        assert_eq!(rx.recv().await, Some(i * 64 + j));
                    }
                    let stamp = if live {
                        tokio::time::Instant::now()
                    } else {
                        start + Duration::from_millis((i * 64 + j) as u64)
                    };
                    sleep.as_mut().reset(stamp + idle);
                }
                samples.push(batch.elapsed().as_nanos() as u64);
                if i % 32 == 31 {
                    tokio::task::yield_now().await;
                }
            }
            assert!(!sleep.is_elapsed());
            assert!(sleep.deadline() >= start + idle);
            samples
        }));
    }
    let mut samples = Samples::default();
    for job in jobs {
        samples.ns.extend(job.await.unwrap());
    }
    samples
}

pub(super) fn run(rt: &tokio::runtime::Runtime, case: &str, rounds: usize) -> serde_json::Value {
    let start = crate::usage::Window::start();
    let mut s = rt.block_on(async {
        match case {
            "refresh" => refresh(rounds, false, false).await,
            "renew" => refresh(rounds, true, false).await,
            "frames" => refresh(rounds, true, true).await,
            "tighten" => tokio::spawn(tighten(rounds)).await.unwrap(),
            "watchdog" => tokio::spawn(watchdog(rounds)).await.unwrap(),
            "earlier" => earlier(rounds).await,
            "ping" => tokio::spawn(actors(rounds, 1)).await.unwrap(),
            "chain" => tokio::spawn(actors(rounds, 4)).await.unwrap(),
            "lanes" => lanes(rounds).await,
            "tree" | "cancel" => tokio::spawn(groups(case == "cancel", rounds))
                .await
                .unwrap(),
            "selfwake" => tokio::spawn(waves("selfwake", rounds)).await.unwrap(),
            "uds" | "tcp" => tokio::spawn(sockets(case == "tcp", rounds)).await.unwrap(),
            "inject" => inject(rounds).await,
            "single" | "double" => Samples {
                ns: deadlines::after_cap(rounds, if case == "single" { 1 } else { 2 }).await,
                ..Samples::default()
            },
            "phase" => Samples {
                ns: tokio::spawn(deadlines::phase_change(rounds)).await.unwrap(),
                ..Samples::default()
            },
            "paced" => {
                let (ns, heavy_ns) = deadlines::paced(rounds).await;
                Samples {
                    ns,
                    heavy: heavy_ns,
                    ..Samples::default()
                }
            }
            "idle" => {
                std::thread::sleep(Duration::from_millis(rounds as u64));
                Samples::default()
            }
            "remote" => waves("local", rounds).await,
            "mixed" => tokio::spawn(waves("mixed", rounds)).await.unwrap(),
            "cpu" => tokio::spawn(waves("cpu", rounds)).await.unwrap(),
            "local" => tokio::spawn(waves("local", rounds)).await.unwrap(),
            "tiny" => tokio::spawn(waves("tiny", rounds)).await.unwrap(),
            "overflow" => tokio::spawn(waves("overflow", rounds)).await.unwrap(),
            "yield" => tokio::spawn(waves("yield", rounds)).await.unwrap(),
            "mutex" => tokio::spawn(waves("mutex", rounds)).await.unwrap(),
            "inline" => tokio::spawn(waves("inline", rounds)).await.unwrap(),
            "blocking" => tokio::spawn(waves("blocking", rounds)).await.unwrap(),
            "handoff" => tokio::spawn(waves("handoff", rounds)).await.unwrap(),
            "timer" => tokio::spawn(waves("timer", rounds)).await.unwrap(),
            "burst" => waves("burst", rounds).await,
            "dispatch" => waves("dispatch", rounds).await,
            "four" => tokio::spawn(waves("four", rounds)).await.unwrap(),
            _ => panic!("unknown workload"),
        }
    });

    let mut row = start.finish();
    let ops = match case {
        "idle" => rounds,
        "uds" | "tcp" => rounds * 32,
        "tighten" | "watchdog" | "refresh" | "renew" | "frames" => s.ns.len() * 64,
        _ => s.ns.len() + s.heavy.len(),
    };
    row["ops"] = ops.into();
    row["primary"] = crate::usage::tails(&mut s.ns);
    row["secondary"] = crate::usage::tails(&mut s.heavy);
    row["requester_changes"] = s.switches.into();
    row["lanes_ns"] = s.lane_ns.into();
    row
}
