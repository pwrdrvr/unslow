"""Generate a diagnostic copy of compare without editing the timed example."""
import argparse
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"unexpected source at {old!r}")
    return source.replace(old, new)


def instrument(source, work):
    if source.count('include!("shared/work.rs")') != 2:
        raise ValueError("both aliases must use the same workload")
    source = source.replace('include!("shared/work.rs")', 'include!("shared/order_run.rs")')
    source = once(source, "struct Job {", """mod order_marks;
struct Job {
    marks: Option<order_marks::Marks>,""")
    source = once(source, "Self {\n            latency_ns:", """Self {
            marks: None,
            latency_ns:""")
    source = once(source, "fn measure(\n", "fn measure(\n    overflows: impl Fn() -> u64,\n")
    source = once(source, "let before = metrics();", """let spills = overflows();
    let before = metrics();""")
    source = once(source, "let after = metrics();", """let after = metrics();
    order_marks::summarize(&batches, s, start, overflows() - spills);""")
    # Match the separate stock and Unslow branches without touching the helper for CT.
    source = once(source, "measure(\n                engine,\n                name,\n                budget,\n                s,\n                |s| rt.block_on(stock::run(s)),",
                  """measure(
                || rt.metrics().worker_overflow_count(0),
                engine,
                name,
                budget,
                s,
                |s| rt.block_on(stock::run(s)),""")
    source = once(source, "measure(\n                engine,\n                name,\n                budget,\n                s,\n                |s| rt.block_on(local::run(s)),",
                  """measure(
                || 0,
                engine,
                name,
                budget,
                s,
                |s| rt.block_on(local::run(s)),""")
    source = once(source, "match engine {", """assert_eq!(budget, 1);
    assert_eq!(case, Case::Fanout);
    match engine {""")
    work = once(work, "(compute(i, s.rounds), thread_id())", """{
                            let entered = Instant::now();
                            let value = compute(i, s.rounds);
                            (value, thread_id(), entered, Instant::now())
                        }""")
    work = once(work, "let (value, on) = child.await.unwrap();", """let (value, on, entered, done) = child.await.unwrap();
                    let observed = Instant::now();""")
    work = once(work, "previous = resumed;", """results.last_mut().unwrap().marks = Some(super::order_marks::Marks {
                        start, entered, done, observed, from, on, resumed,
                    });
                    previous = resumed;""")
    return source, work


def stage(dst, root=ROOT):
    dst.mkdir(parents=True)
    for file in ("Cargo.toml", "Cargo.lock"):
        shutil.copyfile(root / file, dst / file)
    for folder in ("src", "examples"):
        shutil.copytree(root / folder, dst / folder)
    examples = dst / "examples"
    source, work = instrument((examples / "compare.rs").read_text(),
                              (examples / "shared/work.rs").read_text())
    (examples / "order.rs").write_text(source)
    (examples / "shared/order_run.rs").write_text(work)
    shutil.copyfile(Path(__file__).with_name("marks.rs"), examples / "shared/order_marks.rs")
    src = (examples / "order.rs").read_text()
    (examples / "order.rs").write_text(once(src, "mod order_marks;",
                                            '#[path = "shared/order_marks.rs"] mod order_marks;'))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dir", type=Path)
    parser.add_argument("--source", type=Path, default=ROOT)
    args = parser.parse_args()
    stage(args.dir, args.source)
