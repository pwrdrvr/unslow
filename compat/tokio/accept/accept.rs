//! Connect to a new loopback socket and verify the exact pair, even
//! with three of four workers held inside synchronous polls.
mod usage;

use std::net::{SocketAddr, TcpStream as Blocking};
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
use std::sync::mpsc;
use std::thread::{self, ThreadId};
use std::time::{Duration, Instant};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{Notify, oneshot};
use tokio::time::timeout;
use usage::Usage;

#[derive(Clone, Copy)]
enum Mode {
    Yield,
    Notify,
    Accept,
    Connect,
}

fn verify(listener: SocketAddr, client: SocketAddr, server: &TcpStream, remote: SocketAddr) {
    assert_eq!(server.local_addr().unwrap(), listener);
    assert_eq!(remote, client);
    assert_eq!(server.peer_addr().unwrap(), client);
}

async fn one(mode: Mode, bind: &str) -> usize {
    let listener = TcpListener::bind(bind).await.unwrap();
    let addr = listener.local_addr().unwrap();
    match mode {
        Mode::Yield => {
            let ready = AtomicBool::new(false);
            let ((client, turns), (server, peer)) = tokio::join!(
                async {
                    let client = Blocking::connect(addr).unwrap();
                    let mut turns = 0;
                    while !ready.load(SeqCst) {
                        tokio::task::yield_now().await;
                        turns += 1;
                    }
                    (client, turns)
                },
                async {
                    let accepted = listener.accept().await.unwrap();
                    ready.store(true, SeqCst);
                    accepted
                }
            );
            verify(addr, client.local_addr().unwrap(), &server, peer);
            turns
        }
        Mode::Notify => {
            let ready = Notify::new();
            let (client, (server, peer)) = tokio::join!(
                async {
                    let client = Blocking::connect(addr).unwrap();
                    ready.notified().await;
                    client
                },
                async {
                    let accepted = listener.accept().await.unwrap();
                    ready.notify_one();
                    accepted
                }
            );
            verify(addr, client.local_addr().unwrap(), &server, peer);
            0
        }
        Mode::Accept => {
            let client = Blocking::connect(addr).unwrap();
            let (server, peer) = listener.accept().await.unwrap();
            verify(addr, client.local_addr().unwrap(), &server, peer);
            0
        }
        Mode::Connect => {
            let (client, (server, peer)) =
                tokio::try_join!(TcpStream::connect(addr), listener.accept()).unwrap();
            verify(addr, client.local_addr().unwrap(), &server, peer);
            0
        }
    }
}

struct ResultSet {
    worker: ThreadId,
    wall: u128,
    usage: Usage,
    durations: Vec<u128>,
    yields: Vec<usize>,
}

async fn measure(mode: Mode, count: usize, bind: String) -> ResultSet {
    for _ in 0..64 {
        one(mode, &bind).await;
    }
    let mut durations = Vec::with_capacity(count);
    let mut yields = Vec::with_capacity(count);
    let usage = Usage::now();
    let started = Instant::now();
    for _ in 0..count {
        let start = Instant::now();
        let turns = one(mode, &bind).await;
        durations.push(start.elapsed().as_nanos());
        yields.push(turns);
    }
    let wall = started.elapsed().as_nanos();
    let usage = Usage::now().since(usage);
    ResultSet {
        worker: thread::current().id(),
        wall,
        usage,
        durations,
        yields,
    }
}

async fn run(mode: Mode, count: usize, blocked: usize, bind: String) -> ResultSet {
    let root = thread::current().id();
    let mut holds = Vec::new();
    let mut occupants = vec![root];
    for _ in 0..blocked {
        let (entered, active) = oneshot::channel();
        let (release, receive) = mpsc::channel();
        let handle = tokio::spawn(async move {
            entered.send(thread::current().id()).unwrap();
            receive.recv_timeout(Duration::from_secs(15)).unwrap();
        });
        let worker = timeout(Duration::from_secs(2), active)
            .await
            .unwrap()
            .unwrap();
        assert!(!occupants.contains(&worker));
        occupants.push(worker);
        holds.push((release, handle));
    }
    let work = tokio::spawn(measure(mode, count, bind));
    let done = timeout(Duration::from_secs(10), work).await;
    for (release, job) in holds {
        release.send(()).unwrap();
        job.await.unwrap();
    }
    let result = done.unwrap().unwrap();
    assert!(!occupants.contains(&result.worker));
    result
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    let name = &args[1];
    let mode = match name.as_str() {
        "yield" => Mode::Yield,
        "notify" => Mode::Notify,
        "accept" => Mode::Accept,
        "connect" => Mode::Connect,
        _ => panic!("unknown mode"),
    };
    let count: usize = args[2].parse().unwrap();
    let blocked: usize = args[3].parse().unwrap();
    assert!(count > 0 && blocked < 4);
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .enable_all()
        .build()
        .unwrap();
    let ordinal: u16 = args[4].parse().unwrap();
    assert!(ordinal < 64_000);
    let bind = format!("127.94.{}.{}:0", ordinal / 250, 1 + ordinal % 250);
    let mut results = rt.block_on(run(mode, count, blocked, bind));
    assert_eq!(results.durations.len(), count);
    results.durations.sort_unstable();
    let p = |permille: usize| results.durations[(count * permille).div_ceil(1000) - 1];
    let u = results.usage;
    let _darwin = (u.mach_calls, u.unix_calls);
    println!(
        "mode,count,held,wall_ns,user_us,sys_us,switches,voluntary,involuntary,p50_ns,p99_ns,p999_ns,max_ns,yields,ten_yields,max_yields"
    );
    println!(
        "{name},{count},{blocked},{},{},{},{},{},{},{},{},{},{},{},{},{}",
        results.wall,
        u.user_us,
        u.sys_us,
        u.switches,
        u.voluntary,
        u.involuntary,
        p(500),
        p(990),
        p(999),
        p(1000),
        results.yields.iter().sum::<usize>(),
        results.yields.iter().filter(|&&n| n >= 10).count(),
        results.yields.iter().max().unwrap()
    );
}
