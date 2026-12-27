#!/usr/bin/env bash
# Use a clean clone, CPUs 0..7 and a new output directory for each run.
set -euo pipefail
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset CARGO_TARGET_DIR RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
d=$PWD/experiments/rescue
base=28f300332c4453e83c3d7c463aeb107b4860bf14
tip=af564420bda4599733a58326b24287c29e12b94d
variant=${1:-final}
case $variant in
    final|immediate|quiet|reserve) ;;
    *) echo 'choose final, immediate, quiet or reserve' >&2; exit 2 ;;
esac
out=$PWD/target/rescue-$variant
mkdir -p target
mkdir "$out"
git diff --exit-code "$base" "$tip" -- Cargo.toml Cargo.lock examples regression
for arm in before after; do
    dest=$out/$arm
    mkdir "$dest"
    git archive "$base" Cargo.toml Cargo.lock src examples tests regression | tar xf - -C "$dest"
    if [[ $arm = after ]]; then
        if [[ $variant = final ]]; then
            git show "$tip:src/scheduler.rs" >"$dest/src/scheduler.rs"
        else
            (cd "$dest"; patch -p1 <"$d/$variant.patch")
        fi
    fi
    (cd "$dest/regression"; cargo build --release --locked --bin matrix)
done
python3 -B "$d/trial.py" "$out/screen.jsonl" --bin "$out" >"$out/screen.csv"
if [[ $variant != immediate ]]; then
    python3 -B "$d/trial.py" "$out/long.jsonl" --long --bin "$out" >"$out/long.csv"
fi
if [[ $variant = final || $variant = reserve ]]; then
    python3 -B "$d/repeat.py" "$out/repeat.jsonl" --bin "$out" >"$out/repeat.csv"
    for arm in before after; do
        (cd "$out/$arm"; cargo build --locked --release --features tokio --example compare --example rescue)
        bin=$out/$arm/target/release/examples
        objdump -Cd --no-show-raw-insn "$bin/compare" | python3 -B scripts/inspect_native.py >"$out/$arm-asm.csv"
        "$bin/rescue" 100 >"$out/$arm-singleton.csv"
        cat >"$out/$arm.sh" <<'WRAPPER'
#!/usr/bin/env bash
exec taskset -c "0-$(($3-1))" "${0%.sh}/target/release/examples/compare" "$@"
WRAPPER
        chmod +x "$out/$arm.sh"
    done
    python3 -B scripts/pair.py "$out/before.sh" "$out/after.sh" --cpus 1 4 8 \
        --profiles chain compute fanout yield inject echo skew --repeat 6 >"$out/pairs.csv"
fi
printf 'Measurements in %s\n' "$out"
