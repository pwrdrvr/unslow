// Adapted from ci/scheduler/src/main.rs. See SOURCES.md and licenses/.
mod cases;
use rayon::prelude::*;
use std::{hint::black_box, time::Instant};

fn mix(mut x: u64, steps: usize) -> u64 {
    for _ in 0..steps {
        x = (x ^ (x >> 23))
            .wrapping_mul(0xd6e8feb86659fd93)
            .rotate_left(17);
    }
    x
}

#[derive(Clone, Copy)]
enum Shape {
    Balanced,
    Deep,
    Wide,
    Skew,
}

fn tree(s: &rayon::Scope<'_>, shape: Shape, id: usize, n: usize, budget: usize) {
    black_box(mix(id as u64, 24));
    if n == 1 {
        return;
    }
    let left = n - 1;
    let step = match shape {
        Shape::Balanced => left.div_ceil(4),
        Shape::Deep => left.saturating_sub(32).max(1),
        Shape::Wide => 1,
        Shape::Skew => (left - left / 8).min(left - 1).max(1),
    };
    let mut i = 0;
    while i < left {
        let size = step.min(left - i);
        let child = id + 1 + i;
        if budget > 1 {
            s.spawn(move |s| {
                tree(
                    s,
                    shape,
                    child,
                    size,
                    if budget == usize::MAX {
                        budget
                    } else {
                        budget / 2
                    },
                )
            });
        } else {
            tree(s, shape, child, size, 1);
        }
        i += size;
    }
}

fn fork(i: u64, depth: u32, steps: usize) -> u64 {
    if depth == 0 {
        return mix(i, steps);
    }
    let (a, b) = rayon::join(
        || fork(i * 2, depth - 1, steps),
        || fork(i * 2 + 1, depth - 1, steps),
    );
    a ^ b
}

pub struct Job {
    pub case: &'static str,
    data: Vec<u64>,
}

impl Job {
    pub fn new(case: &'static str) -> Self {
        let data = if case == "sort" {
            (1..=262144).map(|i| mix(i, 5)).collect()
        } else {
            vec![]
        };
        Self { case, data }
    }

    // The Rayon code below runs unchanged inside a shared or dedicated pool.
    pub fn execute(&self) -> u64 {
        let case = self.case;
        match case {
            "balanced" | "deep" | "wide" | "skewtree" | "dfs" => {
                let shape = match case {
                    "deep" => Shape::Deep,
                    "wide" => Shape::Wide,
                    "skewtree" => Shape::Skew,
                    _ => Shape::Balanced,
                };
                let budget = if case == "dfs" { 8 } else { usize::MAX };
                rayon::scope(|s| tree(s, shape, 1, 8192, budget));
                0
            }
            "tiny" => fork(1, 15, 2),
            "short-request" => mix(black_box(5), 256),
            "find-middle" => (0..131072u64)
                .into_par_iter()
                .find_any(|x| black_box(*x) == 65536)
                .unwrap(),
            "medium" => fork(1, 13, 512),
            "burst" | "cold" | "hot" => (0..2048u64)
                .into_par_iter()
                .map(|i| mix(i, 12))
                .reduce(|| 0, |a, b| a ^ b),
            "uniform" | "skew" | "split" => (0..131072usize)
                .into_par_iter()
                .with_max_len(if case == "split" { 128 } else { usize::MAX })
                .map(|i| {
                    mix(
                        i as u64,
                        if case == "uniform" {
                            64
                        } else if i < 2048 {
                            3088
                        } else {
                            16
                        },
                    )
                })
                .reduce(|| 0, |a, b| a ^ b),
            "sort" => {
                let mut v = self.data.clone();
                v.par_sort_unstable();
                black_box(&v);
                v[v.len() / 2]
            }
            _ => cases::run(case),
        }
    }
}
// Adapted from ci/scheduler/src/tick.rs. See SOURCES.md and licenses/.
const REGIONS: usize = 8;

pub fn tick(pool: &rayon::ThreadPool, inside: bool, regions: &mut Vec<u128>) -> u64 {
    let mut drive = || {
        let mut digest = 0;
        for i in 0..REGIONS {
            if i != 0 {
                digest ^= mix(black_box(i as u64), 100_000);
            }
            let start = Instant::now();
            let work = || fork(black_box(1), 5, 2048);
            digest ^= if inside { work() } else { pool.install(work) }.rotate_left(i as u32);
            regions.push(start.elapsed().as_nanos());
        }
        digest
    };
    if inside { pool.install(drive) } else { drive() }
}

pub fn run(case: &'static str, workers: usize, rounds: usize, grouped: bool) -> serde_json::Value {
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(workers)
        .thread_name(move |i| format!("{case}-{i}"))
        .build()
        .unwrap();
    let job = Job::new(case);
    let mut samples = Vec::with_capacity(rounds);
    let mut regions = Vec::with_capacity(rounds * REGIONS);
    let operation = |regions: &mut Vec<u128>| {
        if case == "cold" {
            std::thread::sleep(std::time::Duration::from_millis(2));
        } else if case == "burst" {
            black_box(mix(black_box(17), 100_000));
        } else if case.starts_with("tick-") {
            std::thread::sleep(std::time::Duration::from_millis(3));
        }
        let start = Instant::now();
        let result = match case {
            "injected" => {
                pool.in_place_scope(|s| {
                    for i in 0..256 {
                        s.spawn(move |_| {
                            black_box(mix(i, 64));
                        });
                    }
                });
                0
            }
            "tick-inside" | "tick-outside" => tick(&pool, case == "tick-inside", regions),
            _ => pool.install(|| job.execute()),
        };
        (result, start.elapsed().as_nanos() as u64)
    };
    let (expected, _) = operation(&mut regions);
    regions.clear();
    let window = crate::usage::Window::start();
    let mut session = || {
        for _ in 0..rounds {
            let (result, ns) = operation(&mut regions);
            assert_eq!(result, expected);
            samples.push(ns);
        }
    };
    if grouped {
        // Hold the root for a complete session. The jobs and # of worker
        // threads are unchanged. Every inner install uses the same pool.
        assert!(!matches!(
            case,
            "injected" | "cold" | "tick-inside" | "tick-outside"
        ));
        pool.install(session);
    } else {
        session();
    }
    let mut row = window.finish();
    row["ops"] = rounds.into();
    row["result"] = expected.into();
    row["primary"] = crate::usage::tails(&mut samples);
    row["secondary"] =
        crate::usage::tails(&mut regions.into_iter().map(|n| n as u64).collect::<Vec<_>>());
    row
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn same_work_in_both_install_modes() {
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(2)
            .build()
            .unwrap();
        let mut samples = Vec::new();
        assert_eq!(
            tick(&pool, true, &mut samples),
            tick(&pool, false, &mut samples)
        );
        assert_eq!(samples.len(), 2 * REGIONS);
    }
}
