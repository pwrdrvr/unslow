#!/usr/bin/env bash
set -euo pipefail
d=$(cd "$(dirname "$0")" && pwd)
w=$(cd "$1" && pwd)
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
export RUSTFLAGS="--cfg tokio_unstable" CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$w/link}"
unset CARGO_ENCODED_RUSTFLAGS
cd "$w/tree-base"
python3 -B "$d/application.py" "$PWD"
cargo test -q --release --locked -p parity-owner --test reader_placement
cargo build --locked --release -q -p parity-owner \
    --example wait_threshold --example wait_reader --example wait_both
for arm in threshold reader both; do
    cp "$CARGO_TARGET_DIR/release/examples/wait_$arm" "$w/wait-$arm"
done
