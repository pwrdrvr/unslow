//! Fixed-work, idle, occupied and cold-arrival controls for the coordinator.
#[path = "shared/usage.rs"]
mod usage;
use std::sync::mpsc;
use std::time::{Duration, Instant};
use unslow::{Builder, Runtime};
use usage::Usage;

const LIMIT: Duration = Duration::from_secs(2);

fn kernel(id: usize, n: usize) -> u64 {
    let mut value = id as u64;
    for i in 0..n {
        value ^= i as u64;
        value = value.wrapping_mul(0x2545_f491_4f6c_dd1d).rotate_left(23);
    }
    value
}

fn rounds(shape: &str, id: usize) -> usize {
    match shape {
        "compute" => 64_000_000,
        "waves" => 2_000_000,
        "slots" => (1 + id % 4) * 750_000,
        "light" => 16_384,
        _ => panic!("shape"),
    }
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    assert_eq!(args.len(), 4);
    let shape = args[1].as_str();
    let n: usize = args[2].parse().unwrap();
    let mult: usize = args[3].parse().unwrap();
    let rt = Builder::new_multi_thread()
        .cpu_budget(n)
        .threads_per_cpu(mult)
        .build()
        .unwrap();
    assert_eq!(rt.metrics().owners, n);
    let mut task = None;
    let (release, wait) = mpsc::channel();
    if shape == "hold" {
        let (started, ready) = mpsc::channel();
        task = Some(rt.spawn(async move {
            started.send(()).unwrap();
            wait.recv_timeout(LIMIT * 3).unwrap();
        }));
        ready.recv_timeout(LIMIT).unwrap();
    }
    std::thread::sleep(Duration::from_millis(10));
    let before = rt.metrics();

    let u = Usage::now();
    let start = Instant::now();
    let mut samples = vec![];
    let values = match shape {
        "idle" | "hold" => {
            std::thread::sleep(Duration::from_millis(150));
            vec![]
        }
        "compute" | "waves" | "light" => {
            let count = match shape {
                "compute" => n,
                "light" => 4096,
                _ => 32 * n,
            };
            let mut answers = Vec::with_capacity(count);
            // One root poll cannot group launches across generations here.
            let _entered = rt.enter();
            for first in (0..count).step_by(n) {
                let issued = Instant::now();
                let jobs: Vec<_> = (first..first + n)
                    .map(|id| {
                        let cost = rounds(shape, id);
                        rt.spawn(async move { kernel(id, cost) })
                    })
                    .collect();
                for job in jobs {
                    answers.push(unslow::block_on(job).unwrap());
                }
                samples.push(issued.elapsed().as_nanos());
            }
            answers
        }
        "slots" => pipeline(&rt, n, &mut samples),
        "late" => rescue(&rt, &mut samples),
        _ => panic!("bad shape"),
    };
    let wall = start.elapsed().as_nanos();
    let d = Usage::now().since(u);
    let m = rt.metrics();

    if let Some(task) = task {
        release.send(()).unwrap();
        rt.block_on(task).unwrap();
    }
    let jobs = values.len();
    let mut checksum = 0u64;
    for (id, actual) in values.into_iter().enumerate() {
        let expected = if shape == "late" {
            id as u64
        } else {
            kernel(id, rounds(shape, id))
        };
        assert_eq!(actual, expected);
        checksum = checksum.rotate_left(17).wrapping_add(actual);
    }
    let optional = |v: Option<u32>| v.map(|x| x.to_string()).unwrap_or_default();
    let durations = samples
        .iter()
        .map(|x| x.to_string())
        .collect::<Vec<_>>()
        .join(" ");
    println!(
        "{shape},{n},{mult},{jobs},{checksum},{wall},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{durations}",
        d.user_us,
        d.sys_us,
        d.switches,
        d.voluntary,
        d.involuntary,
        optional(d.mach_calls),
        optional(d.unix_calls),
        m.coordinator_checks - before.coordinator_checks,
        m.spawns - before.spawns,
        m.polls - before.polls,
        m.moves() - before.moves(),
        m.stall_moves - before.stall_moves,
        m.handoffs - before.handoffs,
        m.parks - before.parks
    );
}

fn pipeline(rt: &Runtime, n: usize, samples: &mut Vec<u128>) -> Vec<u64> {
    const TOTAL: usize = 192;
    let mut jobs = Vec::with_capacity(TOTAL);
    let (tx, rx) = mpsc::channel();
    let _entered = rt.enter();
    for id in 0..TOTAL {
        if jobs.len() >= n {
            rx.recv_timeout(LIMIT).unwrap();
        }
        let complete = tx.clone();
        let now = Instant::now();
        jobs.push(rt.spawn(async move {
            let wait = now.elapsed().as_nanos();
            let value = kernel(id, rounds("slots", id));
            complete.send(()).unwrap();
            (value, wait)
        }));
    }
    jobs.into_iter()
        .map(|job| {
            let (answer, wait) = unslow::block_on(job).unwrap();
            samples.push(wait);
            answer
        })
        .collect()
}

fn rescue(rt: &Runtime, samples: &mut Vec<u128>) -> Vec<u64> {
    let gap = std::env::var("UNSLOW_STUDY_GAP").map_or(10_000_u64, |t| t.parse().unwrap());
    (0..24)
        .map(|id| {
            let (in_poll, started) = mpsc::channel();
            let (issue, gate) = mpsc::channel();
            let (send, reply) = mpsc::channel();
            let parent = rt.spawn(async move {
                let driver = unslow::worker_id().unwrap();
                in_poll.send(()).unwrap();
                gate.recv_timeout(LIMIT).unwrap();
                let now = Instant::now();
                let child = unslow::spawn(async move {
                    send.send((unslow::worker_id().unwrap(), now.elapsed().as_nanos()))
                        .unwrap();
                    id
                });
                let (helper, delay) = reply.recv_timeout(LIMIT).unwrap();
                assert_ne!(helper, driver);
                (child.await.unwrap(), delay)
            });
            started.recv_timeout(LIMIT).unwrap();
            std::thread::sleep(Duration::from_micros(gap));
            issue.send(()).unwrap();
            let (answer, delay) = rt.block_on(parent).unwrap();
            samples.push(delay);
            answer
        })
        .collect()
}
