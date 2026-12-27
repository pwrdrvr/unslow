"""Generate controlled costs and a separately instrumented order witness."""
from pathlib import Path

# The comparison checks each per-index output using the same compute function
# after the timed section. Change both the caller and its oracle together.
SHAPES = '''
    let slot = index % 16;
    let wave = index / 16;
    let heavy = match rounds {
        1 => slot == 15,
        2 => slot == 0,
        3 => slot == 15 || slot == 0,
        4 => slot == 13 || slot == 14,
        5 => (11..15).contains(&slot),
        6 => wave.is_multiple_of(2),
        7 => wave >= 32,
        8 => true,
        9..=11 => false,
        12 => !slot.is_multiple_of(2),
        _ => unreachable!(),
    };
    let rounds = if heavy {144_000} else {
        match rounds {
            9 => 18_000,
            10 => 1_024,
            _ => 16,
        }
    };'''

EDGE = '''
    let slot = index % 16;
    let wave = index / 16;
    let heavy = match rounds {
        1 => slot == 15 || slot < 2,
        2 => slot == 15 || slot < 3,
        3 => slot == 15 || slot < 5,
        4 => (10..15).contains(&slot),
        5 => slot == 15 || slot < 2 || slot == 14,
        6 => wave < 32,
        7 => wave.is_multiple_of(4),
        8 => slot == 15 || slot < 2 || wave.is_multiple_of(2),
        _ => unreachable!(),
    };
    let rounds = if heavy {144_000} else {16};'''


def sub(text, old, new):
    if text.count(old) != 1:
        raise ValueError(old)
    return text.replace(old, new)


def generate(examples):
    header = (examples / "compare.rs").read_text()
    marker = "fn compute(index: usize, rounds: usize) -> u64 {"
    for name, cost in (("shapes", SHAPES), ("edge", EDGE)):
        (examples / f"{name}.rs").write_text(sub(header, marker, marker + cost))

    # One issuer. A producer poll can finish one wave and submit the next.
    # Record the wave the poll started in. The first one has no predecessor.
    work = (examples / "shared/grouped.rs").read_text()
    work = sub(work, "let end = s.jobs.min(base + s.width);", '''let end = s.jobs.min(base + s.width);
                super::WAVE.store(base, std::sync::atomic::Ordering::Relaxed);''')
    work = sub(work, "let mut values = [0_u64; GROUP];", '''let entered=Instant::now();
                        let mut values = [0_u64; GROUP];''')
    work = sub(work, "(values, thread_id())", '''super::stamp("child", base, first-base, len, entered, Instant::now());
                        (values, thread_id())''')
    work = sub(work, "let mut previous = from;", '''let issued=Instant::now();
                super::stamp("issued",base,0,end-base,issued,issued);
                let mut previous = from;''')
    work = sub(work, "tokio::spawn(client(id, s))", '''tokio::spawn(async move {
        use std::future::{poll_fn,Future};
        let mut app=std::pin::pin!(client(id,s));
        poll_fn(|cx| {
            let base=super::WAVE.load(std::sync::atomic::Ordering::Relaxed);
            let entered=Instant::now();
            let status=app.as_mut().poll(cx);
            super::stamp("producer",base,0,0,entered,Instant::now());
            status
        }).await
    })''')
    (examples / "shared/stamped.rs").write_text(work)
    for prefix in ("group", "mix"):
        src = (examples / f"{prefix}8.rs").read_text()
        src = src.replace("shared/grouped.rs", "shared/stamped.rs")
        src = sub(src, "black_box(run(s.warmup()));", '''black_box(run(s.warmup()));
    EVENTS.lock().unwrap().clear();
    WAVE.store(usize::MAX,Ordering::Relaxed);''')
        src = sub(src, "let after = metrics();", '''let after = metrics();
    let mut items=EVENTS.lock().unwrap();
    items.sort_unstable_by_key(|e|e.5);
    for &(op, base, offset, len, on, a, b) in items.iter(){
        eprintln!("{op},{base},{offset},{len},{on},{},{}",a.duration_since(start).as_nanos(),b.duration_since(a).as_nanos());
    }
    drop(items);''')
        src += '''
static WAVE: AtomicUsize = AtomicUsize::new(usize::MAX);
type Event=(&'static str,usize,usize,usize,usize,Instant,Instant);
static EVENTS: std::sync::Mutex<Vec<Event>>=std::sync::Mutex::new(Vec::new());
fn stamp(op:&'static str, base:usize, offset:usize,len:usize,start:Instant,finish:Instant){
    EVENTS.lock().unwrap().push((op,base,offset,len,thread_id(),start,finish));
}
'''
        (examples / f"stamp{prefix}.rs").write_text(src)


if __name__ == "__main__":
    generate(Path("examples"))
