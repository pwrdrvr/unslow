// This file is compiled against both runtimes in tests/compatibility.rs.
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::time::{Duration, sleep, timeout};

pub async fn round_trip() -> u64 {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let server = tokio::spawn(async move {
        let (mut socket, _) = listener.accept().await.unwrap();
        let number = socket.read_u64().await.unwrap();
        let answer = tokio::spawn(async move {
            sleep(Duration::from_millis(2)).await;
            number * 2
        });
        socket.write_u64(answer.await.unwrap()).await.unwrap();
    });
    let client = tokio::spawn(async move {
        let mut socket = TcpStream::connect(address).await.unwrap();
        socket.write_u64(21).await.unwrap();
        socket.read_u64().await.unwrap()
    });
    timeout(Duration::from_secs(3), async {
        let (sent, got) = tokio::join!(server, client);
        sent.unwrap();
        got.unwrap()
    }).await.expect("loopback deadline exceeded")
}
