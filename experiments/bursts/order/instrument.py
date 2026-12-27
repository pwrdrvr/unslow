"""Build timestamped examples separately from all uninstrumented timing arms."""
from pathlib import Path
import sys

FANOUT = Path(__file__).resolve().parents[2] / "fanout"
sys.path.insert(0, str(FANOUT))
from stage import instrument, once


def generate(destination, wakes):
    examples = destination / "examples"
    src = destination / "src"
    source, work = instrument((examples / "compare.rs").read_text(),
                              (examples / "shared/work.rs").read_text())
    for before, after in [
        ("mod order_marks;", '#[path="shared/order_marks.rs"] mod order_marks;'),
        ("assert_eq!(budget, 1);", "assert!(budget > 1);"),
        ("|| rt.metrics().worker_overflow_count(0),", "|| 0,"),
        ("    let usage = Usage::now();", "    unslow::prepare_observation();\n    let usage = Usage::now();"),
        ("    let after = metrics();", "    let after = metrics();\n    unslow::finish_observation(start);"),
        ("fn thread_id() -> usize {", """fn thread_id() -> usize {
    if let Some(id)=unslow::worker_id() { return id; }"""),
        ('#[path = "shared/caller.rs"]', '#[path = "shared/observation_caller.rs"]'),
    ]:
        source = once(source, before, after)
    caller = (examples / "shared/caller.rs").read_text()
    assert caller.count("measure(") == 2
    (examples / "shared/observation_caller.rs").write_text(caller.replace("measure(", "measure(|| 0,"))
    (examples / "order.rs").write_text(source)
    (examples / "shared/order_run.rs").write_text(work)
    (examples / "shared/order_marks.rs").write_bytes((FANOUT / "marks.rs").read_bytes())
    lib = src / "lib.rs"
    lib.write_text(lib.read_text() + """
pub use scheduler::{prepare_observation,finish_observation};
""")
    sched = src / "scheduler.rs"
    code = once(sched.read_text(), """        Self::move_tasks(src, dst, reason, count, now);
        target.start(dst);""", """        let before = src.depth();
        Self::move_tasks(src, dst, reason, count, now);
        // Both guards are held. Time the ready batch immediately before
        // activation so the recipient cannot have observed it yet.
        let worker = crate::worker_id();
        let stamp=Instant::now();
        lock(&RELEASES).push(Stamp{stamp, worker, destination:target.id,
            count:count.min(256),before,reason});
        target.start(dst);""")
    if wakes:
        before = "        if !q.active && q.workers[q.driver].exchange.is_some() {"
        code = once(code, before, """        if wake && let Some(sender) = crate::worker_id() {
            if self.id==sender { LOCAL.fetch_add(1,Relaxed); } else { REMOTE.fetch_add(1,Relaxed); }
        }
""" + before)
        code += """
static LOCAL: AtomicU64=AtomicU64::new(0);
static REMOTE: AtomicU64=AtomicU64::new(0);"""
    code += """
struct Stamp {
    stamp: Instant,
    worker: Option<usize>,
    destination: usize,
    count: usize,
    before: usize,
    reason: Reason,
}

static RELEASES: Mutex<Vec<Stamp>>=Mutex::new(Vec::new());

/// Reserve space for the measured groups.
pub fn prepare_observation() {
    let mut events=lock(&RELEASES);
    events.clear();
    events.reserve(65_536);"""
    if wakes:
        code += """
    LOCAL.store(0,Relaxed);
    REMOTE.store(0,Relaxed);"""
    code += """
}

/// Emit the recorded transfers after the elapsed timer has stopped.
pub fn finish_observation(start: Instant) {
    let events=std::mem::take(&mut *lock(&RELEASES));"""
    if wakes:
        code += """
    eprintln!("wakes,{},{}",LOCAL.load(Relaxed),REMOTE.load(Relaxed));"""
    code += """
    for x in events {
        if x.stamp >= start {
            eprintln!("{},{},{},{},{},{:?}", x.stamp.duration_since(start).as_nanos(),
                x.worker.map_or(-1, |v| v as i64),x.destination,x.count,x.before,x.reason);
        }
    }
}
"""
    sched.write_text(code)


if __name__ == "__main__":
    series, path = sys.argv[1:]
    assert series in ("stock", "wakes")
    generate(Path(path), series == "wakes")
