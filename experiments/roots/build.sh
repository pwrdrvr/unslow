#!/usr/bin/env bash
# Execute from the Unslow root. Use a new directory on Linux.
set -euo pipefail
root=$PWD
d=$root/experiments/roots
lab=$root/compat/tokio
base=454db4c549ca49aea7d9b50f2525a300585a02ea
runtime=75b9eb50f691c14e3b0e651ffc093d03fe2234c2
if [[ $# != 2 ]]; then
    echo "usage: $0 NEW_DIRECTORY TOKIO_REPO|--compare-only|--prepare-only" >&2
    exit 2
fi
mkdir "$1"
w=$(cd "$1" && pwd)
export PYTHONDONTWRITEBYTECODE=1 CARGO_INCREMENTAL=0
unset CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS RUSTFLAGS
mkdir "$w/reference-runtime" "$w/runtime"
git archive "$base" Cargo.lock Cargo.toml src tests examples | tar xf - -C "$w/reference-runtime"
git archive "$runtime" Cargo.lock Cargo.toml src tests examples | tar xf - -C "$w/runtime"
(cd "$w/reference-runtime" && sha256sum --quiet -c "$root/experiments/coordinator/combined.sha256")
(cd "$w/runtime" && sha256sum --quiet -c "$d/runtime.sha256")
if [[ "$2" == --prepare-only ]]; then exit 0; fi
rustc --edition 2024 -O "$d/oracle.rs" -o "$w/oracle"
"$w/oracle" | cmp - "$d/oracle.csv"
if [[ "$2" == --compare-only ]]; then
    python3 -B "$d/setup.py" --compare-only "$w/tree" "$w/runtime"
else
    python3 -B "$lab/stage.py" --git "$2" "$w/tree" --runtime "$w/runtime"
    python3 -B "$d/setup.py" "$w/tree" "$w/runtime"
fi
(
    cd "$w/reference-runtime"
    export CARGO_TARGET_DIR="$w/reference-lib"
    cargo build --locked --release --features tokio --example compare
    cp "$CARGO_TARGET_DIR/release/examples/compare" "$w/reference"
)
(
    cd "$w/runtime"
    cmp examples/compare.rs "$w/reference-runtime/examples/compare.rs"
    export CARGO_TARGET_DIR="$w/unmodified-lib"
    cargo build --locked --release --features tokio --example compare
    cp "$CARGO_TARGET_DIR/release/examples/compare" "$w/unmodified"
    export CARGO_TARGET_DIR="$w/lib"
    cargo test --locked --test root_placement
    cargo test --release --locked --all-features
    cargo clippy --locked --all-features --all-targets -- -D warnings
    cargo build --release --locked --features tokio --example root_compare
    cp "$CARGO_TARGET_DIR/release/examples/root_compare" "$w/root_compare"
)
(
    cd "$w"
    sha256sum root_compare unmodified reference > binaries.sha256
)
if [[ "$2" != --compare-only ]]; then
    cd "$w/tree"
    export CARGO_TARGET_DIR="$w/link" RUSTFLAGS="--cfg tokio_unstable"
    cargo build --release --locked --example root_wait -p parity-owner
    cp "$CARGO_TARGET_DIR/release/examples/root_wait" "$w/root_wait"
    (cd "$w" && sha256sum root_wait >> binaries.sha256)
fi
cd "$w"
test "$(cut -d' ' -f1 binaries.sha256 | sort -u | wc -l)" -eq "$(wc -l < binaries.sha256)"
for name in reference unmodified root_compare;do
    objdump -Cd --no-show-raw-insn "$name" |
        python3 -B "$root/scripts/inspect_native.py" > "$name-asm.csv"
done
cat binaries.sha256
