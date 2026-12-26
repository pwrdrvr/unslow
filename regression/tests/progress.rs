//! Same futures and checks on both runtimes. See SOURCES.md for the original
//! scheduler failures and the limits of these black-box progress assertions.
#![cfg(all(not(target_family = "wasm"), not(miri)))]
#![allow(
    clippy::duplicate_mod,
    reason = "the same test source must compile under each executor import"
)]

#[path = "progress"]
mod stock {
    use ::tokio;
    mod backlog;
    mod earlier_timer;
    mod last_searcher;
    #[cfg(target_has_atomic = "64")]
    mod metrics;
    mod threaded;

    #[cfg(target_has_atomic = "64")]
    fn live(handle: &tokio::runtime::Handle) -> usize {
        handle.metrics().num_alive_tasks()
    }
}

#[path = "progress"]
mod owner {
    use ::unslow as tokio;
    mod backlog;
    mod earlier_timer;
    mod last_searcher;
    #[cfg(target_has_atomic = "64")]
    mod metrics;
    mod threaded;

    #[cfg(target_has_atomic = "64")]
    fn live(handle: &tokio::runtime::Handle) -> usize {
        handle.metrics().live
    }
}
