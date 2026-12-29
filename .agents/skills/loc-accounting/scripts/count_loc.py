#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["tree-sitter==0.25.2", "tree-sitter-rust==0.24.0"]
# ///
"""Count tracked working-tree SLOC and compare Unslow with local Rust peers."""

import argparse
import errno
import json
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from rust_tests import split_rust

ROOT = Path(__file__).resolve().parents[4]
CRATES = {
    "unslow": {"": "unslow"},
    "rayon": {"": "rayon", "rayon-core/": "rayon-core"},
    "tokio": {name + "/": name for name in ("tokio", "tokio-util", "tokio-stream", "tokio-macros")},
}
BUCKETS = (
    "product",
    "tests",
    "test_support",
    "compat",
    "bench_and_probes",
    "examples",
    "tooling",
    "docs",
    "evidence",
    "config_and_other",
)


def component(repo, path):
    for prefix, crate in CRATES[repo].items():
        if path.endswith(".rs") and (
            path.startswith(prefix + "src/") or path == prefix + "build.rs"
        ):
            return crate
    return None


def bucket(repo, path):
    file = PurePosixPath(path)
    top = file.parts[0]
    if (
        file.suffix in {".md", ".mdx"}
        or file.name.startswith(("LICENSE", "README"))
        or top == "docs"
    ):
        return "docs"
    if file.suffix in {".csv", ".jsonl", ".patch", ".txt", ".sha256", ".trace"} or (
        top in {"experiments", "compat", "regression", "evidence"} and file.suffix == ".json"
    ):
        return "evidence"
    if file.suffix in {".toml", ".json", ".yml", ".yaml"}:
        return "config_and_other"
    if (
        set(file.parts)
        & {
            "tests",
            "test",
            "compile_fail",
            "fuzz",
            "tests-build",
            "tests-integration",
            "stress-test",
        }
        or file.stem in {"test", "tests"}
        or file.stem.endswith(("_test", "_tests"))
        or (file.suffix != ".rs" and file.stem.startswith("test_"))
    ):
        return "tests"
    if top == "tokio-test":
        return "test_support"
    if top == "compat":
        return "compat"
    if top in {"experiments", "regression", "rayon-demo", "benches"} or "benches" in file.parts:
        return "bench_and_probes"
    if top == "examples":
        return "examples"
    if top in {".agents", ".github", "scripts", "ci", "evidence"}:
        return "tooling"
    if component(repo, path):
        return "product"
    return "config_and_other"


def git(root, *args):
    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=root, text=True)


def select(root):
    selected, excluded = set(), {}
    for record in git(root, "ls-files", "-sz").split("\0"):
        if not record:
            continue
        meta, path = record.split("\t", 1)
        mode, _, stage = meta.split()
        if stage != "0" or "\n" in path or "\r" in path:
            raise ValueError(f"unmerged or unrepresentable path {path!r}")
        if mode == "160000":
            excluded[path] = "gitlink"
        elif mode == "120000" or (root / path).is_symlink():
            excluded[path] = "symlink"
        elif path.endswith(".lock") or Path(path).name in {
            "THIRD_PARTY_LICENSES",
            "THIRD-PARTY-NOTICES.md",
        }:
            excluded[path] = "lockfile or generated notice"
        elif not (root / path).is_file():
            excluded[path] = "missing"
        else:
            selected.add(path)
    return selected, excluded


def scan(binary, root, paths, *, deduplicate=True):
    """Retain global duplicate handling even if execve rejects the argument list."""
    command = [binary, "-k", "-i"]
    if deduplicate:
        command.append("--no-duplicates")
    method = "explicit-paths"
    if not paths:
        return {}, [], method
    try:
        run = subprocess.run(
            [*command, "--", *sorted(paths)], cwd=root, text=True, capture_output=True, check=True
        )
    except OSError as exc:
        if exc.errno != errno.E2BIG:
            raise
        method = "isolated-snapshot-dir"
        with tempfile.TemporaryDirectory() as tmp:
            for path in paths:
                dest = Path(tmp) / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / path, dest)
            run = subprocess.run(
                [*command, "."], cwd=tmp, text=True, capture_output=True, check=True
            )
    rows = {}
    for line in run.stdout.splitlines():
        path, lang, sloc, lloc = line.rsplit(":", 3)
        path = path.removeprefix("./")
        if (
            path not in paths
            or path in rows
            or not lang
            or not sloc.isdecimal()
            or not lloc.isdecimal()
        ):
            raise ValueError(f"unexpected loccount record {line!r}")
        rows[path] = (lang, int(sloc))
    return rows, run.stderr.splitlines(), method


def analyze(binary, name, root):
    if git(root, "rev-parse", "--show-prefix").strip():
        raise ValueError(f"{root} must be a Git repository root")
    head = git(root, "rev-parse", "HEAD").strip()
    dirty = bool(git(root, "status", "--porcelain"))
    paths, excluded = select(root)
    groups = {p: bucket(name, p) for p in paths}
    rust = {p for p in paths if component(name, p)}
    if not rust:
        raise ValueError(f"no {name} crate sources in {root}")
    tests, mixed, warnings = split_rust(root, rust, {p for p in rust if groups[p] == "tests"})
    for path in tests:
        groups[path] = "tests"
    rows, diagnostics, method = scan(binary, root, paths)
    warnings.extend(diagnostics)

    # Raw rows already define the surviving copies. Re-deduplicating after
    # masking could erase unrelated files with identical production code.
    with tempfile.TemporaryDirectory() as tmp:
        for path in mixed.keys() & rows.keys():
            dest = Path(tmp) / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(mixed[path])
        remaining, diagnostics, _ = scan(
            binary, Path(tmp), mixed.keys() & rows.keys(), deduplicate=False
        )
        warnings.extend(diagnostics)

    raw = Counter(dict.fromkeys(BUCKETS, 0))
    languages, crates, files = Counter(), Counter(), {}
    modules = defaultdict(Counter)
    rust_tests = 0
    inline = 0
    for path, (lang, sloc) in sorted(rows.items()):
        group = groups[path]
        raw[group] += sloc
        languages[lang] += sloc
        moved = 0
        if group == "product":
            # loccount omits zero-SLOC files entirely.
            product = remaining.get(path, ("Rust", 0))[1] if path in mixed else sloc
            if product > sloc:
                raise ValueError(f"masked SLOC grew in {path}")
            moved = sloc - product
            crate = component(name, path)
            crates[crate] += product
            # Combine scheduler.rs with scheduler/*.rs, and likewise for peers.
            module = path.partition("src/")[2].split("/")[0].removesuffix(".rs") or "build"
            modules[crate][module] += product
            inline += moved
        elif group == "tests" and lang == "Rust":
            rust_tests += sloc
        files[path] = {"language": lang, "bucket": group, "sloc": sloc, "inline_tests": moved}
    adjusted = raw.copy()
    adjusted["product"] -= inline
    adjusted["tests"] += inline
    total = sum(languages.values())
    if sum(adjusted.values()) != total or sum(crates.values()) != adjusted["product"]:
        raise ValueError("inconsistent SLOC totals")
    return {
        "repo": name,
        "root": str(root),
        "head": head,
        "dirty": dirty,
        "method": method,
        "total_sloc": total,
        "raw": raw,
        "adjusted": adjusted,
        "inline_tests": inline,
        "rust_test_sloc": rust_tests + inline,
        "product_by_crate": crates,
        "product_by_module": modules,
        "languages": languages,
        "files": files,
        "excluded": excluded,
        "skipped": sorted(paths - rows.keys()),
        "warnings": warnings,
    }


def markdown(reports, version):
    print(f"Tracked working-tree SLOC · {version} · duplicates counted once per repository\n")
    print(
        "| Repo | Local HEAD | Total | Raw product | Moved to tests | Product | Tests | Tests/product |"
    )
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for r in reports:
        prod, tests = r["adjusted"]["product"], r["adjusted"]["tests"]
        ratio = f"{tests / prod:.2f}×" if prod else "—"
        mark = " (dirty)" if r["dirty"] else ""
        print(
            f"| {r['repo']} | {r['head'][:10]}{mark} | {r['total_sloc']:,} | {r['raw']['product']:,} "
            f"| {r['inline_tests']:,} | {prod:,} | {tests:,} | {ratio} |"
        )
    products = {r["repo"]: r["adjusted"]["product"] for r in reports}
    if "unslow" in products:
        for name, size in products.items():
            if name != "unslow" and size:
                delta = products["unslow"] - size
                print(
                    f"\nUnslow has {products['unslow'] / size:.1%} of {name} product SLOC ({delta:+,})."
                )
    print("\n| Adjusted group | " + " | ".join(products) + " |")
    print("|---|" + "---:|" * len(reports))
    for group in BUCKETS:
        print(f"| {group} | " + " | ".join(f"{r['adjusted'][group]:,}" for r in reports) + " |")
    for r in reports:
        print(
            f"\n**{r['repo']}** · "
            + ", ".join(f"{c} {v:,}" for c, v in sorted(r["product_by_crate"].items()))
            + f" · Rust tests {r['rust_test_sloc']:,}"
        )
        if r["repo"] == "unslow":
            print(
                "\n"
                + ", ".join(f"{m} {v:,}" for m, v in r["product_by_module"]["unslow"].most_common())
            )
        print(
            f"\n{len(r['files'])} counted, {len(r['excluded'])} excluded, {len(r['skipped'])} "
            f"skipped, {len(r['warnings'])} diagnostics. See `--json` for details."
        )
        if r["warnings"]:
            print(f"\nFirst diagnostic — {r['warnings'][0]}")


def default_binary():
    return shutil.which("loccount") or next(
        (
            p
            for p in (Path.home() / ".local/bin/loccount", ROOT / ".build/loc-accounting/loccount")
            if p.is_file()
        ),
        None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--loccount", default=default_binary())
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--unslow-only", action="store_true")
    mode.add_argument(
        "--repo",
        metavar="NAME=PATH",
        action="append",
        help="replace defaults, repeat for each repo",
    )
    args = parser.parse_args()
    if not args.loccount:
        parser.error("loccount not found. See SKILL.md or pass --loccount PATH")
    binary = str(Path(args.loccount).expanduser().resolve())
    targets = {"unslow": ROOT}
    if args.repo:
        targets = {}
        for spec in args.repo:
            name, _, path = spec.partition("=")
            if name not in CRATES or name in targets or not path:
                parser.error("expected a unique unslow, rayon or tokio followed by =PATH")
            targets[name] = Path(path).expanduser().resolve()
    elif not args.unslow_only:
        for name in ("rayon", "tokio"):
            path = Path.home() / "github" / name
            if path.is_dir():
                targets[name] = path
            else:
                print(f"Skipping absent peer {path}", file=sys.stderr)
    version = subprocess.check_output([binary, "-V"], text=True).strip()
    reports = [analyze(binary, name, root) for name, root in targets.items()]
    if args.json:
        print(json.dumps({"loccount": version, "reports": reports}, indent=2, sort_keys=True))
    else:
        markdown(reports, version)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(getattr(error, "stderr", None) or str(error))
