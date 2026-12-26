//! One clock, four streams and occasional long operations. See applications/arrivals.

use serde_json::{Value, json};
use std::hint::black_box;
use std::time::{Duration, Instant};
use usage::tails;

#[path = "../src/usage.rs"]
#[allow(dead_code)]
mod usage;

mod stock {
    use ::tokio;
    include!("arrivals/flow.rs");
}
mod owner {
    use unslow as tokio;
    include!("arrivals/flow.rs");
}

const STREAMS: usize = 4;
const BLOCK: usize = 64;
const OFFSET: usize = 4;
const FOLLOW: usize = 8;
const HOLD: Duration = Duration::from_millis(5);
const STEPS: usize = 128_000;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Path {
    Clean,
    Serial,
    Ordered,
    Independent,
    Isolated,
}

#[derive(Clone, Copy)]
struct Plan {
    path: Path,
    waves: usize,
    period: Duration,
}

struct Request {
    id: usize,
    due: Instant,
    sent: Instant,
}

struct Reply {
    request: Request,
    dequeued: Instant,
    started: Instant,
    finished: Instant,
    answer: u64,
}

// Each 64-wave block has one marked request. Rotate its stream to
// avoid always measuring a particular owner or the first submission.
fn marked(wave: usize) -> usize {
    let block = wave / BLOCK;
    (block * BLOCK + OFFSET) * STREAMS + block % STREAMS
}

fn work(id: usize) -> u64 {
    let mut value = black_box(id as u64 % 17 + 1);
    for _ in 0..STEPS {
        value = value.wrapping_mul(0x9e3779b97f4a7c15).rotate_left(13);
    }
    black_box(value)
}

fn calibrate() -> Value {
    // One serial reference for every configuration, with no scheduler.
    let mut times = Vec::new();
    for sample in 0..10 {
        let start = Instant::now();
        for i in 0..64 {
            black_box(work(i));
        }
        let elapsed = start.elapsed().as_nanos() as u64;
        if sample > 0 {
            times.push(elapsed / 64);
        }
    }
    let ns = *times.clone().select_nth_unstable(4).1;
    json!({"serial_ns": ns, "samples": times, "steps": STEPS})
}

fn collect(plan: Plan, mut row: Value, r: Vec<Reply>) -> Value {
    assert_eq!(r.len(), plan.waves * STREAMS);
    let oracle: [u64; 17] = std::array::from_fn(work);
    let mut sig = 0_u64;
    let mut send = Vec::new();
    let mut receive = Vec::new();
    let mut wait = Vec::new();
    let mut marked_times = Vec::new();
    let mut ordinary = Vec::new();
    let mut followers = Vec::new();
    let mut peers = Vec::new();
    let (mut due_before, mut sent_before, mut overtook) = (0_usize, 0_usize, 0_usize);
    for (id, job) in r.iter().enumerate() {
        let request = &job.request;
        assert_eq!(id, request.id);
        assert_eq!(job.answer, oracle[id % oracle.len()]);
        assert!(request.due <= request.sent && request.sent <= job.dequeued);
        assert!(job.dequeued <= job.started && job.started <= job.finished);
        sig = sig.rotate_left(7).wrapping_add(job.answer ^ id as u64);
        let ns = |end: Instant, start| end.duration_since(start).as_nanos() as u64;
        send.push(ns(request.sent, request.due));
        receive.push(ns(job.dequeued, request.sent));
        wait.push(ns(job.started, job.dequeued));
        let elapsed = ns(job.finished, request.due);
        let wave = id / STREAMS;
        let marker = marked(wave);
        if marker == id {
            if !matches!(plan.path, Path::Clean | Path::Serial) {
                assert!(job.finished.duration_since(job.started) >= HOLD);
            }
            marked_times.push(elapsed);
            continue;
        }
        ordinary.push(elapsed);
        if (OFFSET + 1..=OFFSET + FOLLOW).contains(&(wave % BLOCK)) {
            if id % STREAMS == marker % STREAMS {
                followers.push(elapsed);
                due_before += usize::from(request.due < r[marker].finished);
                sent_before += usize::from(request.sent < r[marker].finished);
                overtook += usize::from(job.finished < r[marker].finished);
            } else {
                peers.push(elapsed);
            }
        }
    }
    let count = plan.waves / BLOCK;
    assert_eq!(marked_times.len(), count);
    assert_eq!(followers.len(), FOLLOW * count);
    assert_eq!(peers.len(), (STREAMS - 1) * FOLLOW * count);
    if matches!(plan.path, Path::Ordered | Path::Serial) {
        assert_eq!(overtook, 0);
    }
    row["digest"] = sig.into();
    row["jobs"] = r.len().into();
    row["waves"] = plan.waves.into();
    row["steps"] = STEPS.into();
    row["period_ns"] = (plan.period.as_nanos() as u64).into();
    row["hold_ns"] = if matches!(plan.path, Path::Clean | Path::Serial) {
        0
    } else {
        HOLD.as_nanos() as u64
    }
    .into();
    row["due_before"] = due_before.into();
    row["sent_before"] = sent_before.into();
    row["overtook"] = overtook.into();
    for (name, mut samples) in [
        ("release", send),
        ("receiver", receive),
        ("dispatch", wait),
        ("marked", marked_times),
        ("ordinary", ordinary),
        ("followers", followers),
        ("peers", peers),
    ] {
        row[name] = tails(&mut samples);
    }
    row
}

fn measure(engine: &str, plan: Plan) -> Value {
    use unslow_regression::{locality, stock};
    let (mut row, replies) = match engine {
        "tokio" | "tokio4" => {
            let n = if engine == "tokio4" { 16 } else { 4 };
            let rt = stock(n);
            stock::run(&rt, plan)
        }
        "unslow" | "unslow4" => {
            let n = if engine == "unslow4" { 4 } else { 1 };
            let rt = locality(STREAMS, n);
            let (mut row, jobs) = owner::run(&rt, plan);
            let m = rt.metrics();
            assert_eq!(m.cpu_budget, STREAMS);
            assert_eq!((m.owners, m.worker_threads), (STREAMS, STREAMS * n));
            assert_eq!(m.spawns, (jobs.len() + STREAMS) as u64);
            row["moves"] = m.moves().into();
            row["handoffs"] = m.handoffs.into();
            (row, jobs)
        }
        _ => panic!("unknown engine"),
    };
    row["engine"] = engine.into();
    row["path"] = format!("{:?}", plan.path).to_lowercase().into();
    collect(plan, row, replies)
}

fn main() {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    if args == ["calibrate"] {
        println!("{}", calibrate());
        return;
    }
    assert_eq!(args.len(), 4, "engine path waves period_ns");
    let path = match args[1].as_str() {
        "clean" => Path::Clean,
        "serial" => Path::Serial,
        "ordered" => Path::Ordered,
        "independent" => Path::Independent,
        "isolated" => Path::Isolated,
        _ => panic!("unknown path"),
    };
    let waves = args[2].parse().unwrap();
    let period = Duration::from_nanos(args[3].parse().unwrap());
    assert!((BLOCK..=65536).contains(&waves) && waves % BLOCK == 0);
    assert!((Duration::from_micros(1)..=Duration::from_millis(10)).contains(&period));
    println!(
        "{}",
        measure(
            &args[0],
            Plan {
                path,
                waves,
                period
            }
        )
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_stream_gets_a_marker_and_the_same_number_of_followers() {
        for lane in 0..STREAMS {
            let wave = lane * BLOCK;
            let marker = (wave + OFFSET) * STREAMS + lane;
            for i in wave..wave + BLOCK {
                assert_eq!(marked(i), marker);
            }
        }
    }

    #[test]
    fn same_work_with_both_consumers_and_executor_aliases() {
        let mut digest = None;
        for engine in ["tokio", "unslow4"] {
            for path in [
                Path::Clean,
                Path::Serial,
                Path::Ordered,
                Path::Independent,
                Path::Isolated,
            ] {
                let row = measure(
                    engine,
                    Plan {
                        path,
                        waves: BLOCK,
                        period: Duration::from_micros(25),
                    },
                );
                assert_eq!(row["jobs"], BLOCK * STREAMS);
                assert_eq!(row["ordinary"]["count"], BLOCK * STREAMS - 1);
                assert_eq!(row["followers"]["count"], FOLLOW);
                assert_eq!(row["peers"]["count"], FOLLOW * 3);
                assert_eq!(row["marked"]["count"], 1);
                if matches!(path, Path::Ordered | Path::Serial) {
                    assert_eq!(row["overtook"], 0);
                }
                assert_eq!(digest.get_or_insert(row["digest"].clone()), &row["digest"]);
            }
        }
    }
}
