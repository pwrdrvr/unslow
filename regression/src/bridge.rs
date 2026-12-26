// Eight independent streams cross the same owned CPU boundary. Only the
// front end and the grouping of the fixed Rayon thread budget vary.
use crate::parallel::Job;
use crate::usage::{Window, tails};
use std::sync::Arc;
use std::time::Instant;
use unslow_regression::cpu::{CpuLanes, Placement};

const STREAMS: usize = 8;

pub(super) fn run(
    rt: &tokio::runtime::Runtime,
    case: &'static str,
    cpus: usize,
    policy: Placement,
    rounds: usize,
) -> serde_json::Value {
    let lanes = Arc::new(CpuLanes::new(cpus, policy).unwrap());
    let jobs = (0..STREAMS)
        .map(|s| {
            Arc::new(Job::new(if case != "bimodal" {
                case
            } else if s == 0 {
                "uniform"
            } else {
                "hot"
            }))
        })
        .collect::<Vec<_>>();
    let mut primary = Vec::with_capacity(STREAMS * rounds);
    let mut secondary = Vec::new();
    let mut results = Vec::with_capacity(STREAMS);
    let mut row = rt.block_on(async {
        let ready = Arc::new(tokio::sync::Barrier::new(STREAMS + 1));
        let go = Arc::new(tokio::sync::Barrier::new(STREAMS + 1));
        let mut clients = Vec::new();
        for (stream, job) in jobs.into_iter().enumerate() {
            let lanes = lanes.clone();
            let ready = ready.clone();
            let go = go.clone();
            clients.push(tokio::spawn(async move {
                let warm = job.clone();
                let expected = lanes.call(stream, move || warm.execute()).await;
                let mut elapsed = Vec::with_capacity(rounds);
                ready.wait().await;
                go.wait().await;
                for _ in 0..rounds {
                    let start = Instant::now();
                    let next = job.clone();
                    let result = lanes.call(stream, move || next.execute()).await;
                    elapsed.push(start.elapsed().as_nanos() as u64);
                    assert_eq!(result, expected);
                }
                (elapsed, expected)
            }));
        }
        ready.wait().await;
        let window = Window::start();
        go.wait().await;
        let mut outputs = Vec::with_capacity(STREAMS);
        for client in clients {
            outputs.push(client.await.unwrap());
        }
        let row = window.finish();
        for (s, (elapsed, result)) in outputs.into_iter().enumerate() {
            results.push(result);
            if case == "bimodal" && s == 0 {
                secondary.extend(elapsed);
            } else {
                primary.extend(elapsed);
            }
        }
        row
    });
    row["ops"] = (rounds * STREAMS).into();
    row["result"] = results.into();
    row["primary"] = tails(&mut primary);
    row["secondary"] = tails(&mut secondary);
    row
}
