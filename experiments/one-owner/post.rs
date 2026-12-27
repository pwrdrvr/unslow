//! Isolate publication. Only the posting loop is inside the measurement.
#[path = "shared/usage.rs"]
mod usage;

use std::sync::mpsc::channel;
use std::time::{Duration, Instant};
use unslow::{Builder, JoinHandle, Runtime};
use usage::Usage;

const JOBS: usize = 8192;
const ROUNDS: usize = 18;

#[inline(never)]
fn publish(rt: &Runtime, tasks: &mut Vec<JoinHandle<usize>>) -> (Usage, u128) {
    let usage = Usage::now();
    let start = Instant::now();
    for i in 0..JOBS {
        tasks.push(rt.spawn(async move { i }));
    }
    let elapsed = start.elapsed().as_nanos();
    (Usage::now().since(usage), elapsed)
}

fn main() {
    let mode = std::env::args().nth(1).unwrap();
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let mut tasks = Vec::with_capacity(JOBS);
    let (mut sum, mut wall, mut user, mut system, mut voluntary, mut involuntary) =
        (0, 0, 0, 0, 0, 0);
    for round in 0..ROUNDS {
        let (signal, start) = channel();
        let (release, held) = channel();
        let guard = rt.spawn(async move {
            signal.send(()).unwrap();
            held.recv_timeout(Duration::from_secs(5)).unwrap();
        });
        start.recv_timeout(Duration::from_secs(5)).unwrap();
        let before = rt.metrics();
        let (usage, elapsed) = match mode.as_str() {
            "external" => publish(&rt, &mut tasks),
            "entered" => {
                let _guard = rt.enter();
                publish(&rt, &mut tasks)
            }
            "inside" => rt.block_on(async { publish(&rt, &mut tasks) }),
            _ => panic!("expected external, entered or inside"),
        };
        let after = rt.metrics();
        assert_eq!(after.spawns - before.spawns, JOBS as u64);
        assert_eq!(after.polls, before.polls);
        release.send(()).unwrap();
        let mut total = 0;
        rt.block_on(async {
            guard.await.unwrap();
            for (i, task) in tasks.drain(..).enumerate() {
                let value = task.await.unwrap();
                assert_eq!(value, i);
                total += value;
            }
        });
        assert_eq!(total, JOBS * (JOBS - 1) / 2);
        if round >= 2 {
            sum += total;
            wall += elapsed;
            user += usage.user_us;
            system += usage.sys_us;
            voluntary += usage.voluntary;
            involuntary += usage.involuntary;
        }
    }
    let jobs = JOBS * (ROUNDS - 2);
    println!("jobs,checksum,wall_ns,user_us,sys_us,voluntary,involuntary");
    println!("{jobs},{sum},{wall},{user},{system},{voluntary},{involuntary}");
}
