// Queue-wait control from Rayon. Fixed at six jobs of each size across widths.
use crate::usage::{Window, tails};
use std::time::Instant;

const WIDTH: usize = 12;
pub const STEPS: [usize; 2] = [4096, 1_048_576];

#[derive(Clone, Copy, Default)]
pub struct Record {
    wait: u64,
    response: u64,
    result: u64,
}

#[inline(never)]
fn work(heavy: bool) -> u64 {
    let mut x = std::hint::black_box(1234567u64);
    for _ in 0..STEPS[usize::from(heavy)] {
        x = (x ^ (x >> 17)).wrapping_mul(0x9e3779b97f4a7c15);
    }
    std::hint::black_box(x)
}

pub fn job(heavy: bool, submitted: Instant) -> Record {
    let wait = submitted.elapsed().as_nanos() as u64;
    let result = work(heavy);
    Record {
        wait,
        result,
        response: submitted.elapsed().as_nanos() as u64,
    }
}

pub fn measure(
    case: &str,
    rounds: usize,
    mut wave: impl FnMut([bool; WIDTH]) -> Vec<Record>,
) -> serde_json::Value {
    let checks = [work(false), work(true)];
    let mut seed = 0x214f651bb18e02ccu64;
    let orders = (0..rounds)
        .map(|_| {
            let mut order = std::array::from_fn(|i| i < WIDTH / 2);
            match case {
                "long-first" => {}
                "short-first" => order.reverse(),
                "shuffled" => {
                    for i in (1..WIDTH).rev() {
                        seed ^= seed << 13;
                        seed ^= seed >> 7;
                        seed ^= seed << 17;
                        order.swap(i, seed as usize % (i + 1));
                    }
                }
                _ => panic!("unknown order"),
            }
            order
        })
        .collect::<Vec<_>>();
    let mut wait = Vec::with_capacity(rounds * WIDTH / 2);
    let mut short = Vec::with_capacity(rounds * WIDTH / 2);
    let mut long = Vec::with_capacity(rounds * WIDTH / 2);
    let window = Window::start();
    for order in orders {
        let jobs = wave(order);
        assert_eq!(jobs.len(), WIDTH);
        for (heavy, r) in order.into_iter().zip(jobs) {
            assert_eq!(r.result, checks[usize::from(heavy)]);
            if heavy {
                long.push(r.response);
            } else {
                short.push(r.response);
                wait.push(r.wait);
            }
        }
    }
    let mut row = window.finish();
    row["ops"] = (rounds * WIDTH).into();
    row["primary"] = tails(&mut short);
    row["secondary"] = tails(&mut long);
    row["short_wait"] = tails(&mut wait);
    row
}

pub fn rayon(case: &str, workers: usize, rounds: usize) -> serde_json::Value {
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(workers)
        .build()
        .unwrap();
    measure(case, rounds, |order| {
        let mut results = vec![Record::default(); WIDTH];
        pool.scope(|s| {
            for (slot, heavy) in results.iter_mut().zip(order) {
                let now = Instant::now();
                s.spawn(move |_| *slot = job(heavy, now));
            }
        });
        results
    })
}
