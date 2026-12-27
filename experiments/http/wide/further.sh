#!/usr/bin/env bash
# Run from a fresh checkout, on a single 32-vCPU Linux machine.
set -euo pipefail
export LC_ALL=C CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-16}"
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR TOKIO_WORKER_THREADS
unset CARGO_PROFILE_RELEASE_LTO CARGO_PROFILE_RELEASE_CODEGEN_UNITS
out="$PWD/target/wide"
if [ "$1" = build ]; then
    bash experiments/http/wide/stages.sh build
    exit 0
fi
cd experiments/http
case "$1" in
  bulk)
    python3 -B -m wide.bulk "$out/bulk-$2.jsonl" --seed "$2"
    ;;
  transfers)
    python3 -B -m wide.transfers "$out/transfers-$2.jsonl" --seed "$2"
    ;;
  service)
    python3 -B -m wide.service "$out/service-$2.jsonl" --seed "$2"
    ;;
  proxy-width)
    python3 -B -m wide.proxy_width target/proxy-width-smoke.jsonl --collect --smoke
    python3 -B -m wide.proxy_width "$out/proxy-width.jsonl" --collect
    wc -l "$out/proxy-width.jsonl"
    ;;
  upstream)
    python3 -B -m wide.upstream target/upstream-smoke.jsonl --collect --smoke
    python3 -B -m wide.upstream "$out/upstream.jsonl" --collect
    wc -l "$out/upstream.jsonl"
    ;;
  placement|width)
    options=()
    if [ "$1" = placement ]; then options+=(--placement); fi
    python3 -B -m wide.width "$out/$1.jsonl" --collect "${options[@]}"
    wc -l "$out/$1.jsonl"
    ;;
  actual-build)
    curl --retry 3 -fsSL https://static.crates.io/crates/oha/oha-1.5.0.crate -o target/oha.crate
    python3 -B oha/build.py target/oha.crate --wide
    python3 -B -m wide.client target/actual-smoke.jsonl --seed 261227327 --smoke
    gzip -n9c target/actual-smoke.jsonl >"$out/actual-preflight.ndjson.gz"
    cp target/clients/identity.json "$out/"
    wc -l target/actual-smoke.jsonl
    ;;
  actual)
    python3 -B -m wide.client "$out/actual-$2.jsonl" --seed "$2"
    wc -l "$out/actual-$2.jsonl"
    ;;
  *) echo 'expected build, width, placement, upstream, proxy-width, actual-build, or actual/transfers/service/bulk and a seed' >&2; exit 2 ;;
esac
