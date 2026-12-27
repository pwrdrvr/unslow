#!/usr/bin/env bash
# Both series use a detached export of the exact same production sources.
set -euo pipefail
d=$(cd "$(dirname "$0")" && pwd)
cd "$d/../.."
rev=af564420bda4599733a58326b24287c29e12b94d
export CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=8 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS
case "$1" in
    groups) programs=(compare alternate {group,mix}{1,2,4,8,16}) ;;
    depth) programs=(group8 mix8) ;;
    *) echo 'Use groups or depth' >&2; exit 1 ;;
esac
action=${2:-build}
case $action in
    stage|build|run) ;;
    *) echo 'Use stage, build or run' >&2; exit 1 ;;
esac
out=$PWD/target/grain-"$1"
mkdir -p target
mkdir "$out"
git archive "$rev" Cargo.lock Cargo.toml src examples tests | tar xf - -C "$out"
cd "$out"
shasum -a 256 --quiet -c "$d/../bursts/order/base.sha256"
python3 -B "$d/build.py" "$1"
if [[ $action == stage ]]; then exit 0; fi
args=()
for program in "${programs[@]}"; do args+=(--example "$program"); done
cargo clippy --locked --features tokio "${args[@]}" -- -Dwarnings
cargo build --locked --release --features tokio "${args[@]}"
(cd target/release/examples && shasum -a 256 "${programs[@]}") >executables.sha256
if [[ $action == run ]]; then
    python3 -B "$d/study.py" --collect "$1" --bin target/release/examples --out screen.csv
fi
