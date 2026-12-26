#![doc = include_str!("../README.md")]
/// Create the stock executor used by the process probes and HTTP client.
pub fn stock(workers: usize) -> tokio::runtime::Runtime {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .unwrap()
}

pub fn locality(workers: usize, factor: usize) -> unslow::runtime::Runtime {
    assert!(matches!(factor, 1 | 4));
    unslow::runtime::Builder::new_multi_thread()
        .cpu_budget(workers)
        .threads_per_cpu(factor)
        .busy_target(100 / factor)
        .enable_all()
        .build()
        .unwrap()
}

pub mod cpu;
