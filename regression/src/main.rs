//! One case and one measured window per process.
mod fair;
mod parallel;
mod usage;

use serde_json::Value;
use unslow_regression::cpu::Placement;
use unslow_regression::{locality, stock};

macro_rules! consumer {
    ($name:ident, $runtime:ident) => {
        mod $name {
            use ::$runtime as tokio;
            mod deadlines {
                use super::tokio;
                include!("deadlines.rs");
            }
            mod churn {
                use super::tokio;
                include!("churn.rs");
            }
            mod remote {
                use super::tokio;
                include!("remote.rs");
            }
            mod ticks {
                use super::tokio;
                include!("ticks.rs");
            }
            mod probe {
                use super::tokio;
                include!("probe.rs");
            }
            mod backlog {
                use super::tokio;
                include!("backlog.rs");
            }
            mod bridge {
                use super::tokio;
                include!("bridge.rs");
            }
            pub fn run(
                rt: &tokio::runtime::Runtime,
                suite: &str,
                case: &'static str,
                workers: usize,
                policy: super::Placement,
                rounds: usize,
            ) -> super::Value {
                match suite {
                    "churn" => churn::run(rt, case, rounds),
                    "remote" => remote::run(rt, case, workers, rounds),
                    "ticks" => ticks::run(rt, case, rounds),
                    "fair" => crate::fair::measure(case, rounds, |order| {
                        rt.block_on(rt.spawn(async move {
                            let mut jobs = Vec::new();
                            for heavy in order {
                                let now = std::time::Instant::now();
                                jobs.push(tokio::spawn(
                                    async move { crate::fair::job(heavy, now) },
                                ));
                            }
                            let mut results = Vec::new();
                            for j in jobs {
                                results.push(j.await.unwrap());
                            }
                            results
                        }))
                        .unwrap()
                    }),
                    "probe" => probe::run(rt, case, rounds),
                    "backlog" => backlog::run(rt, case, workers, rounds),
                    "bridge" => bridge::run(rt, case, workers, policy, rounds),
                    _ => panic!("unknown suite"),
                }
            }
        }
    };
}
consumer!(native, tokio);
consumer!(local, unslow);

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    assert_eq!(args.len(), 5, "SUITE CASE WORKERS ARM ROUNDS");
    let suite = args[0].as_str();
    let case: &'static str = args[1].clone().leak();
    let n: usize = args[2].parse().unwrap();
    let arm = args[3].as_str();
    let rounds = args[4].parse().unwrap();
    assert!(n > 0 && rounds > 0);
    let (runtime, lanes) = arm.split_once('-').unwrap_or((arm, ""));
    let policy = match (suite, lanes) {
        ("bridge", "shared") => Placement::Shared,
        ("bridge", "home") => Placement::Home { width: 1 },
        ("bridge", "pairs") => Placement::Home { width: 2 },
        ("bridge", "spare") => Placement::Spare { width: 1 },
        ("bridge", _) => panic!("missing CPU placement"),
        (_, "") => Placement::Shared,
        _ => panic!("unexpected CPU placement"),
    };
    if case == "handoff" {
        assert_eq!(arm, "tokio", "block_in_place is stock-only");
    }
    let mut row = match (suite, runtime) {
        ("rayon", "rayon" | "session") => parallel::run(case, n, rounds, runtime == "session"),
        ("fair", "rayon") => fair::rayon(case, n, rounds),
        ("control", "os") => usage::control(case, rounds),
        (_, "tokio") => native::run(&stock(n), suite, case, n, policy, rounds),
        (_, "unslow" | "unslow4") => {
            let rt = locality(n, if runtime == "unslow" { 1 } else { 4 });
            let mut row = local::run(&rt, suite, case, n, policy, rounds);
            let metrics = rt.metrics();
            row["cumulative"] = serde_json::json!({
                "workers":metrics.worker_threads, "owners":metrics.owners,
                "spawns":metrics.spawns, "polls":metrics.polls, "moves":metrics.moves(),
                "stall_moves":metrics.stall_moves, "delay_moves":metrics.delay_moves,
                "overload_moves":metrics.overload_moves, "checks":metrics.coordinator_checks,
                "parks":metrics.parks,
            });
            row
        }
        _ => panic!("unknown engine"),
    };
    row["suite"] = suite.into();
    row["case"] = case.into();
    row["workers"] = n.into();
    row["arm"] = arm.into();
    row["rounds"] = rounds.into();
    println!("{row}");
}
