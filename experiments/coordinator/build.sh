#!/usr/bin/env bash
# Invoke from the repository root. Use a fresh directory beneath target/.
set -euo pipefail
root=$PWD
study=$root/experiments/coordinator
base=7c3cc1c9907cb40cc25ed0c3711d14ae51a6ff69
combined=454db4c549ca49aea7d9b50f2525a300585a02ea
mkdir "$1"
out=$(cd "$1" && pwd)
export PYTHONDONTWRITEBYTECODE=1 CARGO_INCREMENTAL=0
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS UNSLOW_STUDY_GAP UNSLOW_STUDY_THRESHOLD

# Measure the coordinator change on its original base, independently of
# 4c31842. The patch excludes all changes to the metrics and their writers.
for arm in normal wait probe; do
    dest="$out/$arm"
    mkdir "$dest"
    git archive "$base" Cargo.toml Cargo.lock src tests examples | tar xf - -C "$dest"
    cp "$study/plain.rs" "$dest/examples/coordinator.rs"
    if [[ "$arm" != normal ]]; then
        git diff "$combined^" "$combined" -- src/scheduler.rs | patch -s -d "$dest" -p1
        git show "$combined:src/scheduler/quiet_tests.rs" > "$dest/src/scheduler/quiet_tests.rs"
        (cd "$dest" && echo '837eb484f92d312b6f76504d274c0178e1310bb9a76a68ad2d8f419aeb5e6412  src/scheduler.rs' | sha256sum -c -)
    fi
    if [[ "$arm" == probe ]]; then
        patch -s -d "$dest" -p1 < "$study/probe.patch"
        (
            cd "$dest"
            echo 'bd4b7efbc523ee8196d292314014747e1d3d423804194d8b3359062d258908d1  src/scheduler.rs' | sha256sum -c -
            echo '83d361a63c350c23b20b8cc46792ad4f4dd9b0c11176dcef37deb6035c3e1412  examples/coordinator.rs' | sha256sum -c -
        )
    fi
done
if [[ "${2:-}" == "--prepare-only" ]]; then exit 0; fi
cd "$out"
for arm in normal wait probe; do
    (
        cd "$arm"
        cargo build --release --locked --features tokio --example coordinator --example compare
        objdump -Cd --no-show-raw-insn target/release/examples/compare |
            python3 -B "$root/scripts/inspect_native.py" > "$out/$arm-asm.csv"
        strace -f -c -o "$out/$arm.trace" target/release/examples/coordinator hold 4 1
    )
done
