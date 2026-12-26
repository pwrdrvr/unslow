// Adapted from Tokio rt_earlier_timer.rs at dea7a470b6.
// Copyright (c) Tokio Contributors. See ../../licenses/TOKIO-MIT.

use super::tokio;
use std::time::Duration;
use tokio::time::{Instant, sleep_until};

#[test]
fn cancelled_registrations_do_not_hide_an_earlier_deadline() {
    for io in [false, true] {
        let mut builder = tokio::runtime::Builder::new_multi_thread();
        builder.worker_threads(2).enable_time();
        if io {
            builder.enable_io();
        }
        let rt = builder.build().unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let join = rt.spawn(async move {
            for _ in 0..32 {
                let late = Instant::now() + Duration::from_secs(30);
                let target = sleep_until(late);
                tokio::pin!(target);
                target.as_mut().reset(late);
                tokio::task::yield_now().await;
                for j in 1..=64 {
                    let temp = sleep_until(late);
                    tokio::pin!(temp);
                    temp.as_mut().reset(late - Duration::from_millis(j));
                }
                let due = Instant::now() + Duration::from_millis(2);
                target.as_mut().reset(due);
                target.await;
                assert!(Instant::now() >= due);
            }
            tx.send(()).unwrap();
        });
        rx.recv_timeout(Duration::from_secs(5)).unwrap();
        rt.block_on(join).unwrap();
    }
}
