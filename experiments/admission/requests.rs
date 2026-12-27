//! One external submitter. The only body change is which side of block_on issues work.
#[path = "shared/usage.rs"]
mod usage;
use std::hint::black_box;
use std::time::Instant;

#[derive(Clone, Copy)]
struct Case {
    inside: bool,
    width: usize,
    waves: usize,
    rounds: usize,
}

#[inline(never)]
fn work(i: usize, rounds: usize) -> u64 {
    let mut x = black_box(i as u64 + 1);
    for _ in 0..rounds {
        x = x
            .wrapping_mul(1_664_525)
            .wrapping_add(1_013_904_223)
            .rotate_left(11);
    }
    black_box(x)
}

type Output = Vec<(u64, u64)>;

macro_rules! program {
    ($runtime:ident) => {
        pub(super) fn run(rt: &$runtime::runtime::Runtime, case: Case) -> Output {
            let mut output = Vec::with_capacity(case.width * case.waves);
            let mut handles = Vec::with_capacity(case.width);
            for wave in 0..case.waves {
                let submit = |handles: &mut Vec<(Instant, $runtime::task::JoinHandle<u64>)>| {
                    for j in 0..case.width {
                        let i = wave * case.width + j;
                        let issued = Instant::now();
                        let handle = rt.spawn(async move { work(i, case.rounds) });
                        handles.push((issued, handle));
                    }
                };
                if !case.inside {
                    submit(&mut handles);
                }
                rt.block_on(async {
                    if case.inside {
                        submit(&mut handles);
                    }
                    for (issued, task) in handles.drain(..) {
                        let value = task.await.unwrap();
                        output.push((value, issued.elapsed().as_nanos() as u64));
                    }
                });
            }
            output
        }
    };
}

mod stock {
    use super::*;
    program!(tokio);
}
mod owner {
    use super::*;
    program!(unslow);
}

fn measure(case: Case, job: impl Fn(Case) -> Output, metrics: impl Fn() -> [u64; 7]) {
    black_box(job(Case {
        waves: case.waves.div_ceil(8),
        ..case
    }));
    let before = metrics();
    let costs = usage::Usage::now();
    let start = Instant::now();
    let results = job(case);
    let wall = start.elapsed().as_nanos();
    let costs = usage::Usage::now().since(costs);
    let mut delta = metrics();
    for (value, old) in delta.iter_mut().zip(before) {
        *value -= old;
    }
    let [spawns, polls, moves, handoffs, parks, activations, checks] = delta;
    let n = case.waves * case.width;
    assert_eq!(results.len(), n);
    let mut times = Vec::with_capacity(n);
    let mut sum = 0_u64;
    for (i, (value, ns)) in results.into_iter().enumerate() {
        assert_eq!(value, work(i, case.rounds));
        sum = sum.wrapping_add(value);
        times.push(ns);
    }
    times.sort_unstable();
    let p = |q: usize| times[(n * q).div_ceil(1000) - 1];
    println!(
        "jobs,checksum,wall_ns,user_us,sys_us,voluntary,involuntary,p50_ns,p99_ns,p999_ns,max_ns,spawns,polls,moves,handoffs,parks,activations,checks"
    );
    println!(
        "{n},{sum},{wall},{},{},{},{},{},{},{},{},{spawns},{polls},{moves},{handoffs},{parks},{activations},{checks}",
        costs.user_us,
        costs.sys_us,
        costs.voluntary,
        costs.involuntary,
        p(500),
        p(990),
        p(999),
        p(1000)
    );
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [arm, where_, workers, width, waves, rounds] = &args[..] else {
        panic!("requests stock|owner external|inside workers width waves rounds");
    };
    let n = workers.parse().unwrap();
    let case = Case {
        inside: match where_.as_str() {
            "inside" => true,
            "external" => false,
            _ => panic!("unknown placement"),
        },
        width: width.parse().unwrap(),
        waves: waves.parse().unwrap(),
        rounds: rounds.parse().unwrap(),
    };
    assert!(n > 0 && case.width > 0 && case.waves > 0);
    match arm.as_str() {
        "stock" => {
            let rt = tokio::runtime::Builder::new_multi_thread()
                .worker_threads(n)
                .enable_all()
                .build()
                .unwrap();
            measure(case, |c| stock::run(&rt, c), || [0; 7]);
        }
        "owner" => {
            let rt = unslow::Builder::new_multi_thread()
                .worker_threads(n)
                .enable_all()
                .build()
                .unwrap();
            assert_eq!((rt.metrics().worker_threads, rt.metrics().owners), (n, n));
            measure(
                case,
                |c| owner::run(&rt, c),
                || {
                    let m = rt.metrics();
                    [
                        m.spawns,
                        m.polls,
                        m.moves(),
                        m.handoffs,
                        m.parks,
                        m.activations,
                        m.coordinator_checks,
                    ]
                },
            );
        }
        _ => panic!("unknown engine"),
    }
}
