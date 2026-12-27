"""Generate both schedulers' bodies once from the frozen comparison."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
SIZES = (1, 2, 4, 8, 16)


def generate(examples, series):
    header = (examples / "compare.rs").read_text()
    work = (examples / "shared/work.rs").read_text()
    begin = work.index("        Case::Fanout | Case::Inject =>")
    end = work.index('        #[cfg(feature = "tokio")]\n        Case::Echo', begin)
    work = work[:begin] + (HERE / "fanout.rs").read_text() + work[end:]
    work = work.replace("let mut sequence", "let sequence")
    (examples / "shared/grouped.rs").write_text(work)

    compute = "fn compute(index: usize, rounds: usize) -> u64 {"
    target = ".busy_target(100 / factor);"
    include = 'include!("shared/work.rs");'
    if header.count(compute) != 1 or header.count(include) != 2 or header.count(target) != 1:
        raise ValueError("unexpected baseline")

    alt = header.replace(
        compute, compute + "\n    let rounds = if index.is_multiple_of(2) { 8 } else { rounds };"
    )
    (examples / "alternate.rs").write_text(alt)
    for size in SIZES:
        for prefix, original in [("group", header), ("mix", alt)]:
            src = original.replace(
                include, f'const GROUP: usize = {size};\n    include!("shared/grouped.rs");'
            )
            if series == "depth" and size == 8:
                src = src.replace(
                    target,
                    target + '''
            b.overload_threshold(std::env::var("UNSLOW_OVERLOAD").unwrap().parse().unwrap());''',
                )
            (examples / f"{prefix}{size}.rs").write_text(src)


if __name__ == "__main__":
    generate(Path("examples"), sys.argv[1])
