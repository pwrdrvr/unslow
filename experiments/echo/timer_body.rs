use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::Barrier;

const CLIENTS: usize = 32;
const SAMPLES: u32 = 150;

pub async fn load() -> (u64, Vec<u64>) {
    let ready = Arc::new(Barrier::new(CLIENTS + 1));
    let finished = Arc::new(AtomicBool::new(false));
    let mut clients = Vec::with_capacity(CLIENTS);
    for _ in 0..CLIENTS {
        let ready = ready.clone();
        let finished = finished.clone();
        clients.push(tokio::spawn(async move {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let address = listener.local_addr().unwrap();
            let server = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                s.set_nodelay(true).unwrap();
                let mut expected = 1;
                loop {
                    let n = s.read_u64().await.unwrap();
                    if n == 0 {
                        return expected - 1;
                    }
                    assert_eq!(n, expected);
                    s.write_u64(!n).await.unwrap();
                    expected += 1;
                }
            });
            let mut socket = TcpStream::connect(address).await.unwrap();
            socket.set_nodelay(true).unwrap();
            ready.wait().await;
            let mut sent = 0;
            loop {
                sent += 1;
                socket.write_u64(sent).await.unwrap();
                assert_eq!(socket.read_u64().await.unwrap(), !sent);
                if finished.load(Ordering::Acquire) {
                    break;
                }
            }
            socket.write_u64(0).await.unwrap();
            assert_eq!(server.await.unwrap(), sent);
            sent
        }));
    }
    let mut lags = Vec::with_capacity(SAMPLES as usize);
    ready.wait().await;
    let start = Instant::now();
    for tick in 1..=SAMPLES {
        let target = start + Duration::from_millis(2) * tick;
        tokio::time::sleep_until(target.into()).await;
        lags.push(target.elapsed().as_nanos() as u64);
    }
    finished.store(true, Ordering::Release);
    let mut jobs = 0;
    for client in clients {
        jobs += client.await.unwrap();
    }
    (jobs, lags)
}
