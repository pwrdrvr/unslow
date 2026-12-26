//! Same process counters used by Unslow's standalone comparison.
#[path = "../../examples/shared/usage.rs"]
mod process;
use process::Usage;
use serde_json::{Value, json};
use std::time::Instant;

pub struct Window(Usage, Instant);

impl Window {
    pub fn start() -> Self {
        Self(Usage::now(), Instant::now())
    }

    pub fn finish(self) -> Value {
        let wall_ns = self.1.elapsed().as_nanos();
        let cpu = Usage::now().since(self.0);
        json!({
            "user_us": cpu.user_us, "sys_us": cpu.sys_us,
            "switches": cpu.switches, "voluntary": cpu.voluntary, "involuntary": cpu.involuntary,
            "mach_calls": cpu.mach_calls, "unix_calls": cpu.unix_calls,
            "wall_ns": wall_ns,
        })
    }
}

pub fn tails(samples: &mut [u64]) -> Value {
    if samples.is_empty() {
        return Value::Null;
    }
    samples.sort_unstable();
    let n = samples.len();
    let q = |p: usize| samples[(n * p).div_ceil(1000) - 1];
    json!({
        "count": n, "total_ns": samples.iter().sum::<u64>(),
        "p50_ns": q(500), "p95_ns": q(950), "p99_ns": q(990), "p999_ns": q(999),
        "max_ns": q(1000), "over_1ms": n - samples.partition_point(|x| *x < 1_000_000),
    })
}

pub fn control(case: &str, rounds: usize) -> Value {
    let mut samples = Vec::with_capacity(rounds);
    let window = Window::start();
    for _ in 0..rounds {
        let start = Instant::now();
        match case {
            "yield-only" => std::thread::yield_now(),
            "noop" => {
                std::hint::black_box(1);
            }
            "bsd-only" => {
                let mut record = std::mem::MaybeUninit::uninit();
                // SAFETY: getrusage writes a valid rusage to this aligned buffer.
                assert_eq!(
                    unsafe { libc::getrusage(libc::RUSAGE_SELF, record.as_mut_ptr()) },
                    0
                );
            }
            _ => panic!("unknown control"),
        }
        samples.push(start.elapsed().as_nanos() as u64);
    }
    let mut row = window.finish();
    row["ops"] = rounds.into();
    row["primary"] = tails(&mut samples);
    row
}

#[cfg(test)]
mod tests {
    #[test]
    fn nearest_rank_and_empty_window() {
        let mut samples: Vec<u64> = (1..=200).rev().collect();
        let row = super::tails(&mut samples);
        assert_eq!(row["p99_ns"], 198);
        assert_eq!(row["p999_ns"], 200);
        assert_eq!(row["total_ns"], 20_100);
        assert!(super::tails(&mut []).is_null());
    }
}
