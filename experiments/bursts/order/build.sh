#!/usr/bin/env bash
# Always export the frozen inputs into a new directory inside this checkout.
set -euo pipefail
d=$(cd "$(dirname "$0")" && pwd)
cd "$d/../../.."
base=af564420bda4599733a58326b24287c29e12b94d
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS
case ${1:?provide a series name} in
    position) arms=(base first tail) ;;
    limit) arms=(base tail bounded) ;;
    direction) arms=(base bounded lifo octet) ;;
    waiter) arms=(base lifo head parent) ;;
    size) arms=(base head weight combo) ;;
    stock) arms=(unslow1) ;;
    wakes) arms=(base bounded) ;;
    *) echo 'Unknown series' >&2; exit 1 ;;
esac
case ${2:-build} in
    stage|build|run) ;;
    *) echo 'Use stage, build or run' >&2; exit 1 ;;
esac
out=$PWD/target/order-"$1"
mkdir -p target
mkdir "$out"
for arm in "${arms[@]}"; do
    root=$out/$arm
    mkdir "$root"
    git archive "$base" Cargo.lock Cargo.toml src examples tests | tar xf - -C "$root"
    (
        cd "$root"
        shasum -a 256 --quiet -c "$d/base.sha256"
        if [[ $arm != base && $arm != unslow1 ]]; then
            patch -p1 < "$d/variants/$arm.patch"
            shasum -a 256 --quiet -c "$d/variants/$arm.sha256"
        fi
        if [[ $arm == bounded && $1 == wakes ]]; then
            printf '\n' >> src/scheduler/burst/tests.rs
            cat "$d/variants/bounded-tests.rs" >> src/scheduler/burst/tests.rs
        fi
        if [[ ${2:-build} != stage && $arm != base && $arm != unslow1 ]]; then
            cargo test --locked --release --all-features
            cargo clippy --locked --all-features --all-targets -- -Dwarnings
        fi
        args=(--example compare)
        case $1 in
            stock|wakes)
                python3 -B "$d/instrument.py" "$1" "$root"
                args=(--example order) ;;
            position) ;;
            *)
                python3 -B "$d/controls.py"
                args+=(--example reverse --example scramble) ;;
        esac
        if [[ ${2:-build} != stage ]]; then
            cargo build --release --locked --features tokio "${args[@]}"
            if [[ $1 != wakes && $1 != stock ]]; then
                objdump -Cd --no-show-raw-insn target/release/examples/compare |
                    python3 -B "$d/../../../scripts/inspect_native.py" >"$out/$arm.csv"
            fi
        fi
    )
done
if [[ ${2:-build} == run ]]; then
    if [[ $1 == stock || $1 == wakes ]]; then
        python3 -B "$d/waves.py" --run "$1" --root "$out"
    else
        python3 -B "$d/study.py" --run "$1" --root "$out"
    fi
fi
