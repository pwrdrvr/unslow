//! Timer lateness during sustained, verified TCP exchanges.
//! Built by confirm.py in the exported crate.
mod stock {
    include!("timer_body.rs");
}
mod local {
    use unslow as tokio;
    include!("timer_body.rs");
}

fn main() {
    let engine = std::env::args().nth(1).unwrap();
    let enabled = std::env::var("BATCH").unwrap() == "on";
    let (count, mut lags, waits) = if engine == "tokio" {
        let rt = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .enable_all()
            .build()
            .unwrap();
        let (count, lags) = rt.block_on(stock::load());
        (count, lags, 0)
    } else {
        let rt = unslow::Builder::new_multi_thread()
            .cpu_budget(1)
            .threads_per_cpu(if engine == "unslow4" { 4 } else { 1 })
            .enable_all()
            .io_batching(enabled)
            .build()
            .unwrap();
        let (count, lags) = rt.block_on(local::load());
        (count, lags, rt.metrics().io_waits)
    };
    lags.sort_unstable();
    let p = |pct: usize| lags[(pct * lags.len()).div_ceil(100) - 1];
    println!("engine,jobs,samples,p50_ns,p95_ns,p99_ns,max_ns,io_waits");
    println!(
        "{engine},{count},{},{},{},{},{},{waits}",
        lags.len(),
        p(50),
        p(95),
        p(99),
        p(100)
    );
}
