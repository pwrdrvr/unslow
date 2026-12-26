// Remote submissions while yielding or respawning work competes for workers.
// These are interference probes. Only foreground work is fixed.
use crate::usage::{Window, tails};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::time::{Duration, Instant};

struct Load {
    stop: AtomicBool,
    polls: AtomicUsize,
}

fn busy(load: &Load) {
    load.polls.fetch_add(1, Relaxed);
    let start = Instant::now();
    while start.elapsed() < Duration::from_micros(10) {
        std::thread::yield_now();
    }
}

fn repeat(load: Arc<Load>, done: tokio::sync::oneshot::Sender<()>) {
    drop(tokio::spawn(async move {
        if load.stop.load(Relaxed) {
            let _ = done.send(());
        } else {
            busy(&load);
            repeat(load, done);
        }
    }));
}

fn chain(n: usize, done: tokio::sync::oneshot::Sender<()>) {
    if n == 0 {
        done.send(()).unwrap();
    } else {
        drop(tokio::spawn(async move { chain(n - 1, done) }));
    }
}

pub(super) fn run(
    rt: &tokio::runtime::Runtime,
    case: &str,
    workers: usize,
    rounds: usize,
) -> serde_json::Value {
    let width = if matches!(case, "busy2" | "chain") {
        1000
    } else {
        10_000
    };
    let load = Arc::new(Load {
        stop: AtomicBool::new(false),
        polls: AtomicUsize::new(0),
    });
    let n = match case {
        "busy1" => 2 * workers,
        "busy2" => workers,
        "idle" | "chain" | "local" => 0,
        _ => panic!("unknown remote workload"),
    };
    let mut done = Vec::new();
    let mut starts = Vec::new();
    for _ in 0..n {
        let (start, ready) = tokio::sync::oneshot::channel();
        let (tx, rx) = tokio::sync::oneshot::channel();
        starts.push(ready);
        done.push(rx);
        let load = load.clone();
        let yield_load = case == "busy1";
        drop(rt.spawn(async move {
            start.send(()).unwrap();
            if yield_load {
                while !load.stop.load(Relaxed) {
                    tokio::task::yield_now().await;
                    busy(&load);
                }
                tx.send(()).unwrap();
            } else {
                repeat(load, tx);
            }
        }));
    }
    for start in starts {
        rt.block_on(start).unwrap();
    }
    let mut samples = Vec::with_capacity(rounds);
    let mut jobs = Vec::with_capacity(width);
    let handle = rt.handle();
    let polls = load.polls.load(Relaxed);
    let window = Window::start();
    for _ in 0..rounds {
        let start = Instant::now();
        if case == "chain" {
            let (tx, rx) = tokio::sync::oneshot::channel();
            drop(rt.spawn(async move {
                chain(width, tx);
            }));
            rt.block_on(rx).unwrap();
        } else if case == "local" {
            rt.block_on(rt.spawn(async move {
                let mut children = Vec::with_capacity(width);
                for i in 0..width {
                    children.push(tokio::spawn(async move { i }));
                }
                for (i, job) in children.into_iter().enumerate() {
                    assert_eq!(job.await.unwrap(), i);
                }
            }))
            .unwrap();
        } else {
            for i in 0..width {
                jobs.push(handle.spawn(async move { i }));
            }
            rt.block_on(async {
                for (i, job) in jobs.drain(..).enumerate() {
                    assert_eq!(job.await.unwrap(), i);
                }
            });
        }
        samples.push(start.elapsed().as_nanos() as u64);
    }
    let mut row = window.finish();
    row["background"] = (load.polls.load(Relaxed) - polls).into();
    load.stop.store(true, Relaxed);
    for task in done {
        rt.block_on(task).unwrap();
    }
    row["ops"] = (rounds * width).into();
    row["primary"] = tails(&mut samples);
    row
}
