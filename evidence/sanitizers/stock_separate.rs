use std::{io::Write, os::unix::net::UnixStream, time::Duration};
use tokio::{io::AsyncReadExt, runtime::Builder, sync::oneshot};

#[test]
fn sockets_with_separate_driver() {
    let runtime = Builder::new_current_thread().enable_all().build().unwrap();
    let handle = runtime.handle().clone();
    let (stop, stopped) = oneshot::channel::<()>();
    let (ready, wait) = std::sync::mpsc::channel();
    let driver = std::thread::spawn(move || {
        runtime.block_on(async {
            ready.send(()).unwrap();
            stopped.await.unwrap();
        });
    });
    wait.recv_timeout(Duration::from_secs(5)).unwrap();
    for _ in 0..64 {
        let (reader, mut writer) = UnixStream::pair().unwrap();
        reader.set_nonblocking(true).unwrap();
        let mut reader = {
            let _guard = handle.enter();
            tokio::net::UnixStream::from_std(reader).unwrap()
        };
        writer.write_all(&[42]).unwrap();
        handle.block_on(async {
            let read = tokio::time::timeout(Duration::from_secs(3), reader.read_u8());
            assert_eq!(read.await.unwrap().unwrap(), 42);
        });
    }
    stop.send(()).unwrap();
    driver.join().unwrap();
}
