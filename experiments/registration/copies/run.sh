#!/usr/bin/env bash
# Linux with an allowed set including CPUs 0 through 7.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1 CARGO_BUILD_JOBS=8 CARGO_INCREMENTAL=0
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS
series=$1
mode=${2:-run}
case "$series" in
    wake) variants=(once every) ;;
    suspend) variants=(park both) ;;
    *) echo "choose wake or suspend" >&2; exit 2 ;;
esac
[[ "$mode" = run || "$mode" = stage ]]
d=$PWD/experiments/registration/copies
out=$PWD/target/registration-$series
rev=af564420bda4599733a58326b24287c29e12b94d
mkdir -p target
mkdir "$out"
for arm in base "${variants[@]}"; do
    root=$out/$arm
    mkdir "$root"
    git archive "$rev" Cargo.toml Cargo.lock src examples tests | tar xf - -C "$root"
    (
        cd "$root"
        if [[ "$arm" != base ]]; then
            patch -p1 <"$d/$arm.patch"
            sha256sum --quiet -c "$d/$arm.sha256"
            if [[ "$mode" = run ]]; then
                cargo clippy --locked --all-features --all-targets -- -Dwarnings
                cargo test --locked --release --all-features
            fi
        fi
        if [[ "$mode" = run ]]; then
            cargo build --locked --release --features tokio --example compare
            sha256sum target/release/examples/compare
            objdump -Cd --no-show-raw-insn target/release/examples/compare |
                python3 -B "$d/../../../scripts/inspect_native.py" >"$out/$arm-asm.csv"
        fi
    )
done
if [[ "$mode" = run ]]; then
    python3 -B "$d/trial.py" --series "$series" --run "$out" \
        --data "$out/observations.csv" >"$out/summary.csv"
fi
