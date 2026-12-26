// Concurrent creation, result collection, cancellation, and handle traffic.
// See SOURCES.md for the original Tokio controls and changes in measurement.
use crate::usage::{Window, tails};
use std::hint::black_box;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{Barrier, mpsc};

const LANES: usize = 12;
const WIDTH: usize = 64;
type Runtime = tokio::runtime::Runtime;

fn node(depth: u8) -> tokio::task::JoinHandle<usize> {
    tokio::spawn(async move {
        if depth == 0 {
            return 1;
        }
        let (left, right) = (node(depth - 1), node(depth - 1));
        1 + left.await.unwrap() + right.await.unwrap()
    })
}

async fn job(case: &str, n: usize) -> usize {
    if case == "yield" || (case == "race" && n > 0) {
        tokio::task::yield_now().await;
    }
    black_box(n)
}

pub(super) fn run(rt: &Runtime, case: &'static str, rounds: usize) -> serde_json::Value {
    match case {
        "current" | "shared" | "mailbox" | "deadline" | "stream" | "timed-stream" => {
            return handles(rt, case, rounds);
        }
        "one" | "wide" | "forest" | "set" | "yield" | "race" => {}
        _ => panic!("unknown churn"),
    }
    let lanes = if case == "one" { 1 } else { LANES };
    let width = if case == "forest" { 63 } else { WIDTH };
    let mut tasks = Vec::with_capacity(lanes);
    let start = Arc::new(Barrier::new(lanes + 1));
    for _ in 0..lanes {
        let start = start.clone();
        tasks.push(rt.spawn(async move {
            let mut set = tokio::task::JoinSet::new();
            let mut joins = Vec::with_capacity(width);
            let mut elapsed = Vec::with_capacity(rounds);
            let mut first = Vec::with_capacity(rounds);
            let mut aborted = 0;
            start.wait().await;
            for _ in 0..rounds {
                let t = Instant::now();
                match case {
                    "forest" => assert_eq!(node(5).await.unwrap(), width),
                    "wide" | "one" => {
                        for i in 0..width {
                            joins.push(tokio::spawn(async move { i }));
                        }
                        for (i, joined) in joins.drain(..).enumerate() {
                            assert_eq!(joined.await.unwrap(), i);
                        }
                    }
                    _ => {
                        for i in 0..width {
                            set.spawn(job(case, i));
                        }
                        let mut seen = 0u64;
                        let mut cancelled = 0;
                        for index in 0..width {
                            match set.join_next().await.expect("missing completion") {
                                Ok(i) => {
                                    assert!(i < width);
                                    let bit = 1 << i;
                                    assert_eq!(seen & bit, 0, "duplicate completion");
                                    seen |= bit;
                                }
                                Err(e) => {
                                    assert!(case == "race" && index != 0 && e.is_cancelled());
                                    cancelled += 1;
                                }
                            }
                            if index == 0 {
                                first.push(t.elapsed().as_nanos() as u64);
                                if case == "race" {
                                    set.abort_all();
                                }
                            }
                        }
                        assert!(set.is_empty());
                        assert_eq!(seen.count_ones() as usize + cancelled, width);
                        aborted += cancelled;
                    }
                }
                elapsed.push(t.elapsed().as_nanos() as u64);
            }
            (elapsed, first, aborted)
        }));
    }
    let mut elapsed = Vec::with_capacity(lanes * rounds);
    let mut first = Vec::with_capacity(lanes * rounds);
    let mut cancelled = 0;
    let window = Window::start();
    rt.block_on(async {
        start.wait().await;
        for task in tasks {
            let (times, earliest, count) = task.await.unwrap();
            elapsed.extend(times);
            first.extend(earliest);
            cancelled += count;
        }
    });
    let mut row = window.finish();
    row["ops"] = (rounds * lanes * width).into();
    row["cancelled"] = cancelled.into();
    row["primary"] = tails(&mut elapsed);
    row["secondary"] = tails(&mut first);
    row
}

fn handles(rt: &Runtime, case: &'static str, rounds: usize) -> serde_json::Value {
    let stream = matches!(case, "stream" | "timed-stream");
    let timed = matches!(case, "deadline" | "timed-stream");
    let start = Arc::new(Barrier::new(if stream { LANES * 2 } else { LANES }));
    let mut times = Vec::with_capacity(rounds * LANES);
    let mut joins = Vec::new();
    let mut senders = Vec::new();
    let window = Window::start();
    for lane in 0..LANES {
        let shared = rt.handle().clone();
        let (tx, mut rx) = mpsc::channel(WIDTH);
        let local = if stream {
            let start = start.clone();
            senders.push(rt.spawn(async move {
                start.wait().await;
                for i in 0..rounds * WIDTH {
                    tx.send((lane, i)).await.unwrap();
                }
            }));
            None
        } else {
            Some(tx)
        };
        let start = start.clone();
        joins.push(rt.spawn(async move {
            let mut samples = Vec::with_capacity(rounds);
            start.wait().await;
            for i in 0..rounds {
                let t = Instant::now();
                if matches!(case, "shared" | "current") {
                    for _ in 0..WIDTH {
                        black_box(if case == "current" {
                            tokio::runtime::Handle::current()
                        } else {
                            shared.clone()
                        });
                    }
                } else {
                    if let Some(tx) = &local {
                        for j in 0..WIDTH {
                            tx.try_send((lane, i * WIDTH + j)).unwrap();
                        }
                    }
                    for j in 0..WIDTH {
                        let value = if timed {
                            tokio::time::timeout(Duration::from_secs(5), rx.recv())
                                .await
                                .expect("stalled")
                        } else {
                            rx.recv().await
                        };
                        assert_eq!(value, Some((lane, i * WIDTH + j)));
                    }
                }
                samples.push(t.elapsed().as_nanos() as u64);
                if i % 32 == 31 {
                    tokio::task::yield_now().await;
                }
            }
            drop(local);
            assert_eq!(rx.recv().await, None);
            samples
        }));
    }
    rt.block_on(async {
        for task in joins {
            times.extend(task.await.unwrap());
        }
        for source in senders {
            source.await.unwrap();
        }
    });
    let mut row = window.finish();
    row["ops"] = (rounds * LANES * WIDTH).into();
    row["primary"] = tails(&mut times);
    row
}
