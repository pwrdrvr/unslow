#!/usr/bin/env bash
set -euo pipefail
ulimit -c 0
export PYTHONDONTWRITEBYTECODE=1 CARGO_BUILD_JOBS=8 CARGO_INCREMENTAL=0
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS
mode=${1:-run}
[[ "$mode" = stage || "$mode" = run ]]
rev=af564420bda4599733a58326b24287c29e12b94d
d=$PWD/experiments/balance
out=$PWD/target/balance-builds
mkdir -p target
mkdir "$out"
for arm in before after; do
    root=$out/$arm
    mkdir "$root"
    git archive "$rev" Cargo.toml Cargo.lock examples tests src | tar xf - -C "$root"
    (
        cd "$root"
        sha256sum --quiet -c "$d/base.sha256"
        if [[ "$arm" = after ]]; then
            mkdir -p src/scheduler/recovery
            patch -p1 <"$d/candidate.patch"
            sha256sum --quiet -c "$d/candidate.sha256"
        fi
        if [[ "$mode" = run ]]; then
            cargo test --release --locked --all-features
            cargo build --quiet --release --locked --features tokio --example compare
        fi
    )
    if [[ "$mode" = stage ]]; then continue; fi
    bin=$root/target/release/examples/compare
    sha256sum "$bin"
    objdump -Cd --no-show-raw-insn "$bin" | python3 -B scripts/inspect_native.py >"$out/$arm-asm.csv"
    printf '#!/usr/bin/env bash\nexec taskset -c 0-$(( $3 - 1 )) %q "$@"\n' "$bin" >"$out/$arm.sh"
    chmod +x "$out/$arm.sh"
done
if [[ "$mode" = stage ]]; then exit 0; fi
python3 -B scripts/pair.py "$out/before.sh" "$out/after.sh" --cpus 1 4 8 --profiles chain compute fanout yield inject echo skew --repeat 12 > "$out/pairs.csv" 2>"$out/pair.log" || { tail -25 "$out/pair.log";exit 1; }
python3 -B "$d/compare.py" "$out/pairs.csv" >"$out/primary.csv"
python3 -B - "$out/pairs.csv" > "$out/subset.csv" <<'PY'
import csv, sys
with open(sys.argv[1]) as f:
    rows = csv.DictReader(f)
    out = csv.DictWriter(sys.stdout, rows.fieldnames)
    out.writeheader()
    for r in rows:
        if r["profile"] in ("chain","compute","yield") and r["budget"] in ("4","8") and r["trial"] == "1" and r["build"] == "base":
            out.writerow(r)
PY
if command -v strace && [[ -f scripts/inspect_linux.py ]]; then
    for arm in before after; do
        python3 -B scripts/inspect_linux.py trace "$out/subset.csv" --binary "$out/$arm.sh" > "$out/$arm-calls.csv"
    done
    echo "Trace complete"
fi
python3 -B "$d/compare.py" "$out/triples.csv" --triples \
    --binaries "$out/before/target/release/examples/compare" \
    "$out/after/target/release/examples/compare" >"$out/controls.csv"
echo "$out"
