//! Compile the same loopback service twice. Axum's own dependency stays stock.
#![allow(
    clippy::duplicate_mod,
    reason = "the same test source must compile under each executor import"
)]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::thread::{self, ThreadId};
use std::time::Duration;

const LIMIT: Duration = Duration::from_secs(5);

#[derive(Debug, Clone, Copy, Eq, PartialEq)]
struct Place {
    thread: ThreadId,
    worker: Option<usize>,
    driver: ::tokio::runtime::Id,
}

fn observe() -> Place {
    Place {
        thread: thread::current().id(),
        worker: unslow::worker_id(),
        driver: ::tokio::runtime::Handle::current().id(),
    }
}

fn request(addr: SocketAddr) -> String {
    let mut stream = TcpStream::connect_timeout(&addr, LIMIT).unwrap();
    stream.set_write_timeout(Some(LIMIT)).unwrap();
    stream.set_read_timeout(Some(LIMIT)).unwrap();
    write!(
        stream,
        "GET / HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut response = String::new();
    stream.take(8192).read_to_string(&mut response).unwrap();
    response
}

#[path = "shared"]
mod stock {
    use ::tokio as runtime;
    const OWNER: bool = false;
    mod service;
}

#[path = "shared"]
mod owner {
    use ::unslow as runtime;
    const OWNER: bool = true;
    mod service;
}
