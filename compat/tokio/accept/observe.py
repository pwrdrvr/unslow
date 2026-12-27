"""Separate progress probe. Do not mix its timings with the normal windows."""
import json
from pathlib import Path
import subprocess
import sys

from run import pilot_source, build, schedule, require


def source():
    src = pilot_source()

    def change(a, b, count=1):
        nonlocal src
        require(src.count(a) == count, "probe source changed: " + a)
        src = src.replace(a, b)

    change('mod usage;', '''use std::sync::atomic::AtomicUsize;
static PROGRESS: AtomicUsize = AtomicUsize::new(0);
fn phase(event: usize) {
    PROGRESS.store((PROGRESS.load(SeqCst) & !15) | event, SeqCst);
}''')
    change('use usage::Usage;', '')
    change('let addr = listener.local_addr().unwrap();', 'let addr = listener.local_addr().unwrap(); phase(2);')
    change('Blocking::connect(addr).unwrap();', 'Blocking::connect(addr).unwrap(); phase(3);', 3)
    change('ready.notified().await;', 'ready.notified().await; phase(5);')
    change('listener.accept().await.unwrap();', 'listener.accept().await.unwrap(); phase(4);', 3)
    change('ready.notify_one();', 'ready.notify_one(); phase(6);')
    change('ready.store(true, SeqCst);', 'ready.store(true, SeqCst); phase(6);')
    change('verify(addr, client.local_addr().unwrap(), &server, peer);',
           'verify(addr, client.local_addr().unwrap(), &server, peer); phase(7);', 4)
    a = src.index('struct ResultSet')
    b = src.index('async fn run(')
    src = src[:a] + '''async fn measure(mode: Mode, count: usize) -> ThreadId {
    for i in 0..count+64 {
        PROGRESS.store(16*i+1, SeqCst);
        one(mode).await;
    }
    PROGRESS.store(16*(count+64)+8, SeqCst);
    thread::current().id()
}

''' + src[b:]
    change("async fn run(mode: Mode, count: usize, blocked: usize) -> ResultSet {",
           "async fn run(mode: Mode, count: usize, blocked: usize, millis: u64) {")
    change('    let work = tokio::spawn(measure(mode, count));\n    let done = timeout(Duration::from_secs(10), work).await;',
           '''    let before = Instant::now();
    let mut work = tokio::spawn(measure(mode, count));
    let initial = timeout(Duration::from_millis(millis), &mut work).await;
    let snapshot = PROGRESS.load(SeqCst);
    let at = before.elapsed().as_micros();
    if initial.is_err() {
        // An observation window. No submission and no worker released.
        std::thread::sleep(Duration::from_millis(50));
    }
    let last = PROGRESS.load(SeqCst);''')
    change('    let result = done.unwrap().unwrap();\n    assert!(!occupants.contains(&result.worker));\n    result',
           '''    let missed = usize::from(initial.is_err());
    let actual = match initial {
        Ok(handle) => handle.unwrap(),
        Err(_) => timeout(Duration::from_secs(4), work).await.unwrap().unwrap(),
    };
    if missed == 0 {
        assert!(!occupants.contains(&actual));
    }
    let complete = PROGRESS.load(SeqCst);
    assert_eq!(complete, 16*(count+64)+8);
    println!("{missed},{at},{snapshot},{last},{complete}");''')
    src = src[:src.index('    let mut results = rt.block_on')] + '''    rt.block_on(run(mode, count, blocked, args[4].parse().unwrap()));
}
'''
    return src


def main(runtime, out, reps, count, millis):
    src = out.parent / (out.name + ".rs")
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(source())
    build(runtime, out, src)
    with (out / "monitor.jsonl").open("x") as f:
        for rep, held, mode, pos, arm in schedule(reps):
            line = subprocess.check_output([out / arm / "accept", mode, str(count), str(held),
                                            str(millis)], text=True, timeout=23)
            missed, micros, at, later, complete = map(int, line.strip().split(","))
            r = dict(rep=rep, held=held, mode=mode, position=pos, arm=arm, count=count,
                     deadline_ms=millis, missed=missed, check_us=micros, at=at,
                     later=later, complete=complete)
            print(json.dumps(r, sort_keys=True), file=f, flush=True)
            if missed:
                print("miss", rep, held, mode, arm, micros, divmod(at, 16), divmod(later, 16),
                      flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), *map(int, sys.argv[3:]))
