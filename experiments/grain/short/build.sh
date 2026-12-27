#!/usr/bin/env bash
# Linux, GNU patch, taskset, Python >=3.10, rustc, Clippy, shasum and binutils.
set -euo pipefail
d=$(cd "$(dirname "$0")" && pwd)
cd "$d/../../.."
rev=af564420bda4599733a58326b24287c29e12b94d
series=${1:?select a series from review.py, order or all}
mode=${2:-build}
case "$mode" in stage|build|run) ;; *) exit 2 ;; esac
export CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=8 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
mkdir -p target
out=$PWD/target/short-"$series"
# A reused target directory could silently pick up another variant.
arms=$(cd "$d" && python3 -B - "$series" <<'PY'
from review import SERIES
import sys
key = sys.argv[1]
if key == "order":
    builds = {"base", "recent", "sampled"}
elif key == "all":
    builds = set().union(*(pair[1] for pair in SERIES.values()))
else:
    builds = set(SERIES[key][1])
print(" ".join(sorted(builds - {"tokio", "twin"})))
PY
)
mkdir "$out"
for arm in $arms; do
    mkdir "$out/$arm"
    git archive "$rev" Cargo.lock Cargo.toml src examples tests | tar xf - -C "$out/$arm"
    (
        cd "$out/$arm"
        shasum -a 256 --quiet -c "$d/../../bursts/order/base.sha256"
        if [[ $arm != base ]]; then
            patch -s -p1 <"$d/variants/$arm.patch"
            shasum -a 256 --quiet -c "$d/variants/$arm.sha256"
            if [[ $mode != stage ]]; then
                cargo clippy --locked --all-targets --all-features -- -Dwarnings
                cargo test --release --locked --all-features
            fi
        fi
        python3 -B "$d/../build.py" groups
        python3 -B "$d/prepare.py"
        shasum -a 256 examples/{shapes,edge,group8,mix8,stampgroup,stampmix}.rs \
            examples/shared/{grouped,stamped}.rs > "$out/$arm.inputs"
        shasum -a 256 --quiet -c "$d/data/inputs.sha256"
        if [[ $mode == stage ]]; then exit 0; fi
        cargo build --release --locked --features tokio --example compare \
          --example group8 --example mix8 --example edge --example shapes \
          --example stampgroup --example stampmix
        shasum -a 256 target/release/examples/{group8,mix8,shapes,edge,compare} > "$out/$arm.executables"
        objdump -Cd --no-show-raw-insn target/release/examples/compare |
            python3 -B "$d/../../../scripts/inspect_native.py" > "$out/$arm.native.csv"
    )
done
for arm in $arms; do
    cmp "$out/base.inputs" "$out/$arm.inputs"
done
if [[ $mode != run ]]; then exit 0; fi
if [[ $series == all ]]; then
    series=$(cd "$d" && python3 -B -c 'from review import SERIES;print(*SERIES, "order")')
fi
for field in $series; do
    if [[ $field == order ]]; then
        python3 -B "$d/order.py" --builds "$out" --collect "$out/order.jsonl" > "$out/order.csv"
    else
        python3 -B "$d/review.py" --builds "$out" --series "$field" \
            --collect "$out/$field.csv" > "$out/$field-summary.csv"
    fi
done
