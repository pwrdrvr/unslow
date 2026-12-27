//! Loopback-only Pingora proxy. Check placement at the actual upstream decision.
#[path = "../../../examples/shared/usage.rs"]
mod usage;

use async_trait::async_trait;
use pingora_core::protocols::Digest;
use pingora_core::server::{Server, configuration::ServerConf};
use pingora_core::upstreams::peer::HttpPeer;
use pingora_proxy::{ProxyHttp, Session};
use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr};
use std::sync::Once;
use std::sync::atomic::{AtomicUsize, Ordering};
use usage::Usage;

// Only cold upstream opens touch the counter. Read at the warm and final barriers.
static OPENED: AtomicUsize = AtomicUsize::new(0);

struct Relay {
    target: SocketAddr,
    workers: usize,
    pooled: bool,
    by_client: bool,
}

fn control() {
    let stdin = std::io::stdin();
    let command = |expected: &str| {
        let mut input = String::new();
        stdin.read_line(&mut input).unwrap();
        assert_eq!(input.trim(), expected);
    };
    command("start");
    let warm = OPENED.load(Ordering::Relaxed);
    let before = Usage::now();
    println!("started");
    std::io::stdout().flush().unwrap();
    command("stop");
    let d = Usage::now().since(before);
    println!(
        "usage {} {} {} {} {warm} {}",
        d.user_us,
        d.sys_us,
        d.voluntary,
        d.involuntary,
        OPENED.load(Ordering::Relaxed) - warm
    );
    std::io::stdout().flush().unwrap();
}

#[async_trait]
impl ProxyHttp for Relay {
    type CTX = ();
    fn new_ctx(&self) {}

    async fn upstream_peer(
        &self,
        session: &mut Session,
        _: &mut (),
    ) -> pingora_core::Result<Box<HttpPeer>> {
        static CHECK: Once = Once::new();
        CHECK.call_once(|| {
            let handle = tokio::runtime::Handle::current();
            let count = handle.metrics().num_workers();
            let flavor = handle.runtime_flavor();
            assert_eq!(count, if self.pooled { self.workers } else { 1 });
            assert_eq!(
                flavor,
                if self.pooled {
                    tokio::runtime::RuntimeFlavor::MultiThread
                } else {
                    tokio::runtime::RuntimeFlavor::CurrentThread
                }
            );
            #[cfg(feature = "owner")]
            assert!(
                tokio::worker_id().is_some(),
                "handler outside a scheduled worker"
            );
            println!(
                "engine {} {flavor:?} {count}",
                std::any::type_name_of_val(&handle)
            );
            std::io::stdout().flush().unwrap();
        });
        let mut peer = HttpPeer::new(self.target, false, String::new());
        if self.by_client {
            // Each persistent client has a distinct port on the same IPv4 loopback pair.
            // Isolate reuse by connection without changing the origin or the HTTP bytes.
            let addr = session.client_addr().and_then(|a| a.as_inet()).unwrap();
            peer.group_key = u64::from(addr.port());
        }
        Ok(Box::new(peer))
    }

    async fn connected_to_upstream(
        &self,
        _: &mut Session,
        reused: bool,
        _: &HttpPeer,
        _: std::os::unix::io::RawFd,
        _: Option<&Digest>,
        _: &mut (),
    ) -> pingora_core::Result<()> {
        if !reused {
            OPENED.fetch_add(1, Ordering::Relaxed);
        }
        Ok(())
    }
}

fn main() {
    let mut args = std::env::args().skip(1);
    let workers: usize = args.next().unwrap().parse().unwrap();
    let pooled: bool = args.next().unwrap().parse().unwrap();
    let listen: u16 = args.next().unwrap().parse().unwrap();
    let port: u16 = args.next().unwrap().parse().unwrap();
    let by_client = match args.next().as_deref() {
        Some("per-client") => true,
        Some("shared") | None => false,
        _ => panic!("invalid upstream pool"),
    };
    assert!(args.next().is_none() && (1..=32).contains(&workers));
    let config = ServerConf {
        threads: workers,
        work_stealing: pooled,
        pid_file: "service.pid".into(),
        upgrade_sock: "service.sock".into(),
        grace_period_seconds: Some(0),
        graceful_shutdown_timeout_seconds: Some(1),
        ..Default::default()
    };
    let mut server = Server::new_with_opt_and_conf(None, config);
    server.bootstrap();
    let relay = Relay {
        target: SocketAddr::from((Ipv4Addr::LOCALHOST, port)),
        workers,
        pooled,
        by_client,
    };
    let mut service = pingora_proxy::http_proxy_service(&server.configuration, relay);
    service.add_tcp(&format!("127.0.0.1:{listen}"));
    server.add_service(service);
    std::thread::spawn(control);
    server.run_forever();
}
