// Adapted from benches/examples/scheduler_deadlines/probes.rs. See SOURCES.md and licenses/.
use std::time::{Duration, Instant};
use tokio::io::AsyncReadExt;
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio::sync::{mpsc, oneshot};

fn burn(us: u64) {
    let start = Instant::now();
    while start.elapsed() < Duration::from_micros(us) {
        std::hint::spin_loop();
    }
}

// Three nested spawns put the innermost task at the LIFO cap. A
// pre-existing receiver can run concurrently with the remaining CPU work.
pub(crate) async fn after_cap(rounds: usize, width: usize) -> Vec<u64> {
    let mut samples = Vec::with_capacity(rounds);
    let (tx, mut rx) = mpsc::unbounded_channel::<Instant>();
    let (ack, mut replies) = mpsc::unbounded_channel();
    let receiver = tokio::spawn(async move {
        while let Some(t) = rx.recv().await {
            ack.send(t.elapsed().as_nanos() as u64).unwrap();
        }
    });
    for _ in 0..rounds {
        let sender = tx.clone();
        let (done, wait) = oneshot::channel();
        drop(tokio::spawn(async move {
            drop(tokio::spawn(async move {
                drop(tokio::spawn(async move {
                    drop(tokio::spawn(async move {
                        // Let any searcher from the remote submission settle.
                        burn(30);
                        sender.send(Instant::now()).unwrap();
                        if width == 2 {
                            drop(tokio::spawn(async {}));
                        }
                        burn(200);
                        done.send(()).unwrap();
                    }));
                }));
            }));
        }));
        samples.push(replies.recv().await.unwrap());
        wait.await.unwrap();
    }
    drop(tx);
    receiver.await.unwrap();
    samples
}

// Alternate phases. Most relay sends immediately await another
// message, but every 127th send is followed by synchronous work.
// An odd period samples different positions within a LIFO chain.
pub(crate) async fn phase_change(rounds: usize) -> Vec<u64> {
    let (tx, mut rx) = mpsc::channel(1);
    let (reply, mut replies) = mpsc::channel(1);
    let relay = tokio::spawn(async move {
        while let Some(slow) = rx.recv().await {
            reply
                .send(if slow { Some(Instant::now()) } else { None })
                .await
                .unwrap();
            if slow {
                burn(200);
            }
        }
    });
    let mut samples = Vec::with_capacity(rounds);
    for n in 1..=rounds * 127 {
        tx.send(n % 127 == 0).await.unwrap();
        if let Some(start) = replies.recv().await.unwrap() {
            samples.push(start.elapsed().as_nanos() as u64);
        }
    }
    drop(tx);
    relay.await.unwrap();
    samples
}

pub(crate) async fn paced(rounds: usize) -> (Vec<u64>, Vec<u64>) {
    use std::io::Write;
    #[cfg(unix)]
    let (mut writer, reader) = std::os::unix::net::UnixStream::pair().unwrap();
    #[cfg(windows)]
    let (mut writer, reader) = {
        // The Windows control uses loopback TCP. Record this separately from UDS.
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let writer = std::net::TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        writer.set_nodelay(true).unwrap();
        (writer, listener.accept().unwrap().0)
    };
    reader.set_nonblocking(true).unwrap();
    #[cfg(unix)]
    let mut reader = UnixStream::from_std(reader).unwrap();
    #[cfg(windows)]
    let mut reader = tokio::net::TcpStream::from_std(reader).unwrap();
    let load = background_ping();
    let epoch = Instant::now() + Duration::from_millis(10);
    let period = Duration::from_millis(1);
    let producer = std::thread::spawn(move || {
        let mut due = epoch;
        for _ in 0..rounds {
            std::thread::sleep(due.saturating_duration_since(Instant::now()));
            writer.write_all(&[1]).unwrap();
            due += period;
        }
    });
    let io = tokio::spawn(async move {
        let mut times = Vec::with_capacity(rounds);
        let mut due = epoch;
        for _ in 0..rounds {
            reader.read_u8().await.unwrap();
            times.push(due.elapsed().as_nanos() as u64);
            due += period;
        }
        times
    });
    let timer = tokio::spawn(async move {
        let mut times = Vec::with_capacity(rounds);
        let mut due = epoch;
        for _ in 0..rounds {
            tokio::time::sleep_until(due.into()).await;
            times.push(due.elapsed().as_nanos() as u64);
            due += period;
        }
        times
    });
    let result = (io.await.unwrap(), timer.await.unwrap());
    producer.join().unwrap();
    stop_ping(load).await;
    result
}

type Tasks = (tokio::task::JoinHandle<()>, tokio::task::JoinHandle<()>);

pub(crate) fn background_ping() -> Tasks {
    let (tx, mut rx) = mpsc::channel(1);
    let (reply, mut replies) = mpsc::channel(1);
    let relay = tokio::spawn(async move {
        while let Some(()) = rx.recv().await {
            if reply.send(()).await.is_err() {
                break;
            }
        }
    });
    let load = tokio::spawn(async move {
        loop {
            tx.send(()).await.unwrap();
            replies.recv().await.unwrap();
        }
    });
    (load, relay)
}

pub(crate) async fn stop_ping((load, relay): Tasks) {
    load.abort();
    let _ = load.await;
    relay.await.unwrap();
}
