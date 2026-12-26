// A fixed release clock, with serial processing inside or outside a worker.
// Missed slots remain in the denominator. See SOURCES.md.
use crate::usage::{Window, tails};
use std::hint::black_box;
use std::time::{Duration, Instant};

const REGIONS: usize = 8;
const WIDTH: usize = 4;
const PERIOD_NS: u64 = 1_000_000;

fn mix(mut x: u64, n: usize) -> u64 {
    for _ in 0..n {
        x = x.wrapping_mul(0x9e3779b97f4a7c15).rotate_left(13);
    }
    black_box(x)
}

fn serial(i: usize) -> u64 {
    mix(black_box(1 + (i % 17) as u64), 30_000)
}

fn step(state: u64, lane: usize) -> u64 {
    mix(black_box(state ^ (lane as u64 + 1)), 1500)
}

fn combine(state: u64, answer: u64) -> u64 {
    state.rotate_left(7).wrapping_add(answer)
}

fn oracle(i: usize) -> u64 {
    let mut result = serial(i);
    for _ in 0..REGIONS {
        let start = result;
        for lane in 0..WIDTH {
            result = combine(result, step(start, lane));
        }
    }
    result
}

async fn regions(mut state: u64) -> (u64, [u64; REGIONS], u64) {
    let mut times = [0; REGIONS];
    let mut latency = 0;
    let mut tasks = Vec::with_capacity(WIDTH);
    for time in &mut times {
        let wave = Instant::now();
        for lane in 0..WIDTH {
            let submitted = Instant::now();
            tasks.push(tokio::spawn(async move {
                let delay = submitted.elapsed().as_nanos() as u64;
                (step(state, lane), delay)
            }));
        }
        for task in tasks.drain(..) {
            let (answer, delay) = task.await.unwrap();
            latency = latency.max(delay);
            state = combine(state, answer);
        }
        *time = wave.elapsed().as_nanos() as u64;
    }
    (state, times, latency)
}

pub(super) fn run(rt: &tokio::runtime::Runtime, case: &str, rounds: usize) -> serde_json::Value {
    let answers: [u64; 17] = std::array::from_fn(oracle);
    let mut response = Vec::with_capacity(rounds);
    let mut waves = Vec::with_capacity(rounds * REGIONS);
    let mut waiting = Vec::with_capacity(rounds);
    let mut expired = 0;
    let window = Window::start();
    let epoch = Instant::now();
    let mut available = epoch;
    for i in 0..rounds {
        let due = epoch + Duration::from_nanos(PERIOD_NS * i as u64);
        if available > due {
            continue;
        }
        while let Some(left) = due.checked_duration_since(Instant::now()) {
            std::thread::sleep(left);
        }
        let (result, durations, max_wait) = match case {
            "inside" => rt
                .block_on(rt.spawn(async move { regions(serial(i)).await }))
                .unwrap(),
            "outside" => rt.block_on(regions(serial(i))),
            _ => panic!("unknown tick"),
        };
        available = Instant::now();
        assert_eq!(result, answers[i % 17]);
        let elapsed = available.duration_since(due).as_nanos() as u64;
        expired += usize::from(elapsed > PERIOD_NS);
        response.push(elapsed);
        waves.extend(durations);
        waiting.push(max_wait);
    }
    let mut row = window.finish();
    row["ops"] = response.len().into();
    row["offered"] = rounds.into();
    row["dropped"] = (rounds - response.len()).into();
    row["late_ticks"] = expired.into();
    row["rate"] = (1_000_000_000 / PERIOD_NS).into();
    row["primary"] = tails(&mut response);
    row["secondary"] = tails(&mut waves);
    row["dispatch"] = tails(&mut waiting);
    row
}
