#!/usr/bin/env bash
# Use a fresh tree. To reuse the root benchmark's default binary, pass its path.
set -euo pipefail
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
export LC_ALL=C PYTHONDONTWRITEBYTECODE=1 CARGO_INCREMENTAL=0
rev=bf21eb79e9729d6decc4035cd8683afb93454c68
out=target/native-results
work=target/waves
test ! -e "$work"
mkdir -p "$out" "$work/bin"
for arm in compare half; do
    if [[ $arm = compare && -n ${1:-} ]]; then
        cp "$1" "$work/bin/compare"
        continue
    fi
    dir="$work/$arm"
    mkdir "$dir"
    git archive "$rev" Cargo.toml Cargo.lock src examples | tar xf - -C "$dir"
    if [[ $arm = half ]]; then
        python3 - "$dir/src/context.rs" <<'PY'
from pathlib import Path
import sys
f = Path(sys.argv[1])
original = f.read_text()
line = "a.remaining = core.config.overload.min(32) - 1;"
if original.count(line) != 1:
    raise SystemExit("root admission changed")
f.write_text(original.replace(line, line.replace("min(32)", "min(16)")))
PY
    fi
    (cd "$dir"; cargo build --locked --release --features tokio --example compare)
    cp "$dir/target/release/examples/compare" "$work/bin/$arm"
done
sha256sum "$work/bin/"* >"$out/waves.txt"
python3 -B experiments/platform/waves.py "$out/waves.csv" --bin "$work/bin" >"$work/report.csv"
