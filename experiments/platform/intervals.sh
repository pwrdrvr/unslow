#!/usr/bin/env bash
# Test the public coordinator knobs without changing the measured work.
set -euo pipefail
export LC_ALL=C CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
rev=bf21eb79e9729d6decc4035cd8683afb93454c68
d=target/intervals
out=target/native-results
test ! -e "$d"
mkdir -p "$d" "$out"
git archive "$rev" Cargo.toml Cargo.lock src examples | tar xf - -C "$d"
python3 - "$d/examples/compare.rs" <<'PY'
from pathlib import Path
import sys
f = Path(sys.argv[1])
source = f.read_text()
marker = "            let mut b = unslow::Builder::new_multi_thread();"
if source.count(marker) != 1:
    raise SystemExit("unexpected setup")
f.write_text(source.replace(marker, marker+"""
            let depth = std::env::var("TEST_DEPTH").unwrap().parse().unwrap();
            let interval = std::env::var("TEST_INTERVAL_US").unwrap().parse().unwrap();
            b.overload_threshold(depth)
                .check_interval(std::time::Duration::from_micros(interval));"""))
PY
(cd "$d"; cargo build --release --locked --features tokio --example compare)
bin=$d/target/release/examples/compare
sha256sum "$bin" >"$out/intervals.txt"
python3 -B experiments/platform/intervals.py "$out/intervals.csv" --bin "$bin" >"$d/summary.csv"
