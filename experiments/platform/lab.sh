#!/usr/bin/env bash
# Separate, paired four-core run of the unmodified public regression client.
set -euo pipefail
base=d5813d4e1e66a487f7137e9ae08d83028ce4e878
after=bf21eb79e9729d6decc4035cd8683afb93454c68
out=target/revision-lab
unset CARGO_TARGET_DIR RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
git diff --quiet "$base" "$after" -- regression Cargo.toml examples/shared/usage.rs
git diff --quiet "$base" -- regression/run.py regression/workloads.py regression/checkout.py
test ! -e "$out"
mkdir -p "$out" target/native-results
for v in base after; do
    mkdir "$out/$v"
    git archive "${!v}" Cargo.toml src examples regression | tar xf - -C "$out/$v"
done
if [[ ${1:-} = stage ]]; then exit 0; fi
for v in base after; do
    (cd "$out/$v/regression"; python3 -B run.py --build)
done
mask=$(lscpu -p=CPU,CORE,SOCKET | awk -F, '!/^#/ && !seen[$3 FS $2]++ && n<4 {printf "%s%s",n?",":"",$1; n++} END{print ""; if(n<4)exit 1}')
taskset -c "$mask" python3 -B experiments/platform/lab.py target/native-results/revisions.jsonl --bin "$out"
