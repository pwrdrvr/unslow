//! Fixed-work process benchmark. See scripts/bench.py for balanced repetitions.
use std::hint::black_box;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;
use unslow::Metrics;

#[path = "shared/usage.rs"]
mod usage;
use usage::Usage;

#[cfg(feature = "tokio")]
#[path = "shared/caller.rs"]
mod caller;

mod stock {
    include!("shared/work.rs");
}
mod local {
    use unslow as tokio;
    include!("shared/work.rs");
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Case {
    Chain,
    Fanout,
    Inject,
    Yield,
    #[cfg(feature = "tokio")]
    Echo,
}

#[derive(Clone, Copy)]
struct Settings {
    case: Case,
    jobs: usize,
    clients: usize,
    width: usize,
    rounds: usize,
}

impl Settings {
    fn drivers(&self) -> bool {
        #[cfg(feature = "tokio")]
        {
            self.case == Case::Echo
        }
        #[cfg(not(feature = "tokio"))]
        {
            false
        }
    }

    fn warmup(self) -> Self {
        Self {
            jobs: (self.jobs / 8).max(self.clients).min(self.jobs),
            ..self
        }
    }
}

// Each useful job has one deterministic input and a sequential oracle. Keep
// the same non-inlined computation for both monomorphizations.
#[inline(never)]
fn compute(index: usize, rounds: usize) -> u64 {
    let mut v = black_box(index as u64 + 1);
    for _ in 0..rounds {
        v = v
            .wrapping_mul(1_664_525)
            .wrapping_add(1_013_904_223)
            .rotate_left(11);
    }
    black_box(v)
}

fn thread_id() -> usize {
    static ALLOC: AtomicUsize = AtomicUsize::new(0);
    thread_local! {
        static ID: usize = ALLOC.fetch_add(1, Ordering::Relaxed);
    }
    ID.with(|id| *id)
}

struct Job {
    latency_ns: u64,
    value: u64,
    edges: u64,
    resumes: u64,
}

impl Job {
    fn new(start: Instant, value: u64, edges: u64, resumes: u64) -> Job {
        Self {
            latency_ns: start.elapsed().as_nanos() as u64,
            value,
            edges,
            resumes,
        }
    }
}

const HEADER: &str = "engine,case,budget,workers,owners,jobs,clients,width,rounds,checksum,wall_ns,user_us,sys_us,cpu_ns_job,jobs_sec,cores,switches,voluntary,involuntary,p50_ns,p95_ns,p99_ns,p999_ns,max_ns,cross_edges,resume_changes,moves,stall_moves,delay_moves,overload_moves,batches,handoffs,parks,checks,polls,spawns,mach_calls,unix_calls";

fn measure(
    engine: &str,
    name: &str,
    budget: usize,
    s: Settings,
    run: impl Fn(Settings) -> Vec<Vec<Job>>,
    metrics: impl Fn() -> Option<Metrics>,
) {
    black_box(run(s.warmup()));
    let before = metrics();
    let usage = Usage::now();
    let start = Instant::now();
    let batches = run(s);
    let elapsed = start.elapsed();
    let cpu = Usage::now().since(usage);
    let after = metrics();

    // Freeze clocks and process counters before validation or sorting.
    let mut checksum = 0u64;
    let mut latencies = Vec::with_capacity(s.jobs);
    let (mut edges, mut resumes) = (0, 0);
    for (client, batch) in batches.into_iter().enumerate() {
        for (ordinal, job) in batch.into_iter().enumerate() {
            let index = client + s.clients * ordinal;
            assert_eq!(
                job.value,
                compute(index, s.rounds),
                "bad result for job {index}"
            );
            checksum = checksum.wrapping_add(job.value);
            latencies.push(job.latency_ns);
            edges += job.edges;
            resumes += job.resumes;
        }
    }
    assert_eq!(latencies.len(), s.jobs);
    latencies.sort_unstable();
    let p = |permille: usize| latencies[(permille * latencies.len()).div_ceil(1000) - 1];
    let cpu_seconds = (cpu.user_us + cpu.sys_us) as f64 * 1e-6;
    let wall = elapsed.as_secs_f64();
    let (workers, owners) = match &after {
        Some(m) => (m.worker_threads, m.owners),
        None if engine == "tokio-ct" => (0, 1),
        None => (budget, budget),
    };
    let delta = |f: fn(&Metrics) -> u64| match (&before, &after) {
        (Some(before), Some(after)) => (f(after) - f(before)).to_string(),
        _ => String::new(),
    };
    let counters = [
        delta(Metrics::moves),
        delta(|m| m.stall_moves),
        delta(|m| m.delay_moves),
        delta(|m| m.overload_moves),
        delta(|m| m.batches),
        delta(|m| m.handoffs),
        delta(|m| m.parks),
        delta(|m| m.coordinator_checks),
        delta(|m| m.polls),
        delta(|m| m.spawns),
        cpu.mach_calls.map(|x| x.to_string()).unwrap_or_default(),
        cpu.unix_calls.map(|x| x.to_string()).unwrap_or_default(),
    ]
    .join(",");
    println!("{HEADER}");
    println!(
        "{engine},{name},{budget},{workers},{owners},{},{},{},{},{checksum},{},{},{},{:.3},{:.3},{:.4},{},{},{},{},{},{},{},{},{edges},{resumes},{counters}",
        s.jobs,
        s.clients,
        s.width,
        s.rounds,
        elapsed.as_nanos(),
        cpu.user_us,
        cpu.sys_us,
        cpu_seconds * 1e9 / s.jobs as f64,
        s.jobs as f64 / wall,
        cpu_seconds / wall,
        cpu.switches,
        cpu.voluntary,
        cpu.involuntary,
        p(500),
        p(950),
        p(990),
        p(999),
        p(1000),
    );
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    assert!(
        args.len() == 7
            || (args.len() == 8 && matches!(args[0].as_str(), "tokio-ct" | "unslow-ct")),
        "usage: compare ENGINE CASE BUDGET JOBS CLIENTS WIDTH ROUNDS [CALLER_EVENT_INTERVAL]"
    );
    let engine = args[0].as_str();
    let name = args[1].as_str();
    let number = |i: usize| args[i].parse::<usize>().expect("expected integer");
    let budget = number(2);
    let case = match name {
        "chain" => Case::Chain,
        "fanout" => Case::Fanout,
        "inject" => Case::Inject,
        "yield" => Case::Yield,
        #[cfg(feature = "tokio")]
        "echo" => Case::Echo,
        _ => panic!("use chain, fanout, inject, yield, or echo (feature tokio)"),
    };
    let s = Settings {
        case,
        jobs: number(3),
        clients: number(4),
        width: number(5),
        rounds: number(6),
    };
    assert!(budget > 0 && s.jobs >= s.clients && s.clients > 0 && s.width > 0);
    assert!(case != Case::Inject || s.clients == 1);
    match engine {
        #[cfg(feature = "tokio")]
        "tokio-ct" | "unslow-ct" | "unslow-separate" => {
            assert_eq!(budget, 1, "a caller drives exactly one owner");
            let interval = args
                .get(7)
                .map(|arg| arg.parse().expect("invalid event interval"));
            caller::run(engine, name, s, interval);
        }
        "tokio" => {
            let mut b = tokio::runtime::Builder::new_multi_thread();
            b.worker_threads(budget);
            if s.drivers() {
                b.enable_all();
            }
            let rt = b.build().unwrap();
            measure(
                engine,
                name,
                budget,
                s,
                |s| rt.block_on(stock::run(s)),
                || None,
            );
        }
        "unslow1" | "unslow4" => {
            let factor = if engine == "unslow4" { 4 } else { 1 };
            let mut b = unslow::Builder::new_multi_thread();
            b.cpu_budget(budget)
                .threads_per_cpu(factor)
                .busy_target(100 / factor);
            if s.drivers() {
                b.enable_all();
            }
            let rt = b.build().unwrap();
            measure(
                engine,
                name,
                budget,
                s,
                |s| rt.block_on(local::run(s)),
                || Some(rt.metrics()),
            );
        }
        _ => panic!("use tokio, unslow1, unslow4 or a caller engine (feature tokio)"),
    }
}
