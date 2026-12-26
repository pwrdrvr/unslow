//! One executable for both ends. The client is always stock Tokio.
use unslow_regression::{locality, stock};
mod native {
    include!("../service.rs");
}
mod local {
    use unslow as tokio;
    include!("../service.rs");
}
fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let n = args[2].parse().unwrap();
    if args[0] != "server" {
        // The client can only re-exec this very same binary.
        let mut client = args;
        client[0] = std::env::current_exe()
            .unwrap()
            .into_os_string()
            .into_string()
            .unwrap();
        native::run(stock(2), &client);
        return;
    }
    match std::env::var("SERVER_ARM").unwrap().as_str() {
        "tokio" => native::run(stock(n), &args),
        "unslow" => local::run(locality(n, 1), &args),
        "unslow4" => local::run(locality(n, 4), &args),
        _ => panic!("unknown server runtime"),
    }
}
