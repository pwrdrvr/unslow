#!/usr/bin/env bash
# Run from the repository root with Xcode command line tools and a new path.
set -euo pipefail
root=$PWD
study=$root/compat/tokio/counts
mkdir "$1"
out=$(cd "$1" && pwd)
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
export CARGO_INCREMENTAL=0 CARGO_TARGET_DIR="$out/target"
before=7c3cc1c9907cb40cc25ed0c3711d14ae51a6ff69
integrated=454db4c549ca49aea7d9b50f2525a300585a02ea
rustc -Vv
for label in before integrated; do
    tree="$out/$label"
    mkdir "$tree"
    git archive "${!label}" Cargo.toml Cargo.lock src examples | tar xf - -C "$tree"
    cp "$study/observer.rs" "$tree/examples/"
    (
        cd "$tree"
        cargo clean --release -p unslow
        cargo build --locked --release --example observer
        bin="$CARGO_TARGET_DIR/release/examples/observer"
        shasum -a 256 "$bin"
        xcrun llvm-objdump -Cd --no-show-raw-insn "$bin" > "$out/$label.s"
        python3 -B "$study/assembly.py" "$root/scripts" < "$out/$label.s" > "$out/$label.csv"
    )
done
