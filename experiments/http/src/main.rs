//! HTTP/1.1 over loopback. The same source runs as a stock client or server
//! and as an Unslow client or server. The price service is always stock.
mod cart;
#[path = "../../../examples/shared/usage.rs"]
mod usage;
use serde_json::{Value, json};
use std::io::{self, Write};
use std::time::Instant;
use usage::Usage;

mod stock {
    use ::tokio;
    const OWNER: bool = false;
    include!("application.rs");
}
mod owner {
    use unslow as tokio;
    const OWNER: bool = true;
    include!("application.rs");
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Route {
    Echo,
    Download,
    Upload,
    Quote,
    Fork,
    Prices,
}

impl Route {
    fn path(self) -> &'static str {
        match self {
            Self::Echo => "/echo",
            Self::Download => "/download",
            Self::Upload => "/upload",
            Self::Quote => "/quote",
            Self::Fork => "/fork",
            Self::Prices => unreachable!(),
        }
    }

    fn cart(self) -> bool {
        matches!(self, Self::Quote | Self::Fork)
    }
}

#[derive(Clone, Copy)]
struct Config {
    route: Route,
    size: usize,
    port: u16,
    lanes: usize,
    jobs: usize,
}

fn emit(value: Value) {
    println!("{value}");
    io::stdout().flush().unwrap();
}

fn expect(word: &str) {
    let mut line = String::new();
    io::stdin().read_line(&mut line).unwrap();
    assert_eq!(line.trim(), word);
}

fn costs(u: Usage) -> Value {
    json!({"user_us":u.user_us, "sys_us":u.sys_us,
           "voluntary":u.voluntary,"involuntary":u.involuntary,
           "switches":u.switches,"mach_calls":u.mach_calls,"unix_calls":u.unix_calls})
}

fn percentile(sorted: &[u64], permille: usize) -> u64 {
    sorted[(permille * sorted.len()).div_ceil(1000) - 1]
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    assert_eq!(
        args.len(),
        9,
        "ENGINE WORKERS serve|call ROUTE SIZE PORT LANES JOBS"
    );
    let engine = args[1].as_str();
    let workers: usize = args[2].parse().unwrap();
    let client = match args[3].as_str() {
        "serve" => false,
        "call" => true,
        _ => panic!("role"),
    };
    let route = match args[4].as_str() {
        "echo" => Route::Echo,
        "upload" => Route::Upload,
        "download" => Route::Download,
        "quote" => Route::Quote,
        "fork" => Route::Fork,
        "prices" => Route::Prices,
        _ => panic!("route"),
    };
    let config = Config {
        route,
        size: args[5].parse().unwrap(),
        port: args[6].parse().unwrap(),
        lanes: args[7].parse().unwrap(),
        jobs: args[8].parse().unwrap(),
    };
    assert!(workers > 0 && config.size <= 8 * 1024 * 1024);
    if client {
        assert!(config.jobs > 0 && config.lanes > 0 && config.jobs.is_multiple_of(config.lanes));
        assert!(config.port > 0 && route != Route::Prices);
    } else {
        assert_eq!(config.port > 0, route.cart());
        if route == Route::Prices {
            assert_eq!(engine, "tokio");
        }
    }
    if engine.ends_with("-ct") {
        assert_eq!(workers, 1);
    }
    let caller = engine.ends_with("-ct");
    let shards = engine.ends_with("-sharded");
    match engine {
        "tokio" | "tokio-ct" | "tokio-sharded" => {
            stock::run(config, workers, caller, client, shards)
        }
        "unslow" | "unslow-ct" | "unslow-sharded" => {
            owner::run(config, workers, caller, client, shards)
        }
        _ => panic!("engine"),
    }
}
