//! Loopback-only Pingora proxy. Check placement at the actual upstream decision.
#[path = "../../../examples/shared/usage.rs"]
mod usage;

use async_trait::async_trait;
use pingora_core::server::{Server, configuration::ServerConf};
use pingora_core::upstreams::peer::HttpPeer;
use pingora_proxy::{ProxyHttp, Session};
use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr};
use std::sync::Once;
use usage::Usage;

struct Relay {
    target: SocketAddr,
    workers: usize,
    pooled: bool,
}

fn control() {
    let stdin = std::io::stdin();
    let command = |expected: &str| {
        let mut input = String::new();
        stdin.read_line(&mut input).unwrap();
        assert_eq!(input.trim(), expected);
    };
    command("start");
    let before = Usage::now();
    println!("started");
    std::io::stdout().flush().unwrap();
    command("stop");
    let d = Usage::now().since(before);
    println!(
        "usage {} {} {} {}",
        d.user_us, d.sys_us, d.voluntary, d.involuntary
    );
    std::io::stdout().flush().unwrap();
}

#[async_trait]
impl ProxyHttp for Relay {
    type CTX = ();
    fn new_ctx(&self) {}

    async fn upstream_peer(
        &self,
        _: &mut Session,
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
        Ok(Box::new(HttpPeer::new(self.target, false, String::new())))
    }
}

fn main() {
    let mut args = std::env::args().skip(1);
    let workers: usize = args.next().unwrap().parse().unwrap();
    let pooled: bool = args.next().unwrap().parse().unwrap();
    let listen: u16 = args.next().unwrap().parse().unwrap();
    let port: u16 = args.next().unwrap().parse().unwrap();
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
    };
    let mut service = pingora_proxy::http_proxy_service(&server.configuration, relay);
    service.add_tcp(&format!("127.0.0.1:{listen}"));
    server.add_service(service);
    std::thread::spawn(control);
    server.run_forever();
}
