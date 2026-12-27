#!/usr/bin/env bash
# From a full clone on x86-64 Linux, with CPUs 0 through 7 available.
set -euo pipefail
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
unset UNSLOW_TEST_STALL_US UNSLOW_TEST_DISABLE UNSLOW_TEST_IDLE
study=$1
mode=${2:-run}
case "$study" in
    threshold|idle|directed|sampled|multiple) variant=$study ;;
    long) variant=multiple ;;
    *) echo "unknown study" >&2; exit 2 ;;
esac
[[ "$mode" = stage || "$mode" = run ]]
rev=af564420bda4599733a58326b24287c29e12b94d
d=$PWD/experiments/balance
out=$PWD/target/balance-$study
mkdir -p target
mkdir "$out"
git archive "$rev" Cargo.toml Cargo.lock examples tests src | tar xf - -C "$out"
(
    cd "$out"
    mkdir -p src/scheduler/recovery
    patch -p1 <"$d/$variant.patch"
    sha256sum --quiet -c "$d/$variant.sha256"
)
if [[ "$mode" = stage ]]; then
    exit 0
fi
(
    cd "$out"
    cargo build --locked --release --features tokio --example compare
    if [[ "$variant" = multiple ]]; then
        cargo test --locked --all-features --lib scheduler::recovery
    fi
)
bin=$out/target/release/examples/compare
sha256sum "$bin"
objdump -Cd --no-show-raw-insn "$bin" | python3 -B scripts/inspect_native.py >"$out/asm.csv"
python3 -B "$d/study.py" --study "$study" --data "$out/launches.jsonl" \
    --binary "$bin" >"$out/summary.csv"
echo "$out"
