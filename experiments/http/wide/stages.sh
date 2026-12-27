#!/usr/bin/env bash
# Invoke from the checkout root on one idle Linux host. No parallel panels.
set -euo pipefail
export LC_ALL=C CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-16}"
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR TOKIO_WORKER_THREADS
unset CARGO_PROFILE_RELEASE_LTO CARGO_PROFILE_RELEASE_CODEGEN_UNITS
results="$PWD/target/wide"
mkdir -p "$results"
case "$1" in
    build)
        test ! -e "$results/machine.txt"
        {
            git rev-parse HEAD
            rustc --version --verbose
            cargo --version
            python3 --version
            uname -srm
            . /etc/os-release
            echo "$PRETTY_NAME"
            lscpu | grep -E '^(Architecture|CPU\(s\)|Model name|Thread\(s\) per core|Core\(s\) per socket|Socket\(s\)|NUMA node\(s\)):' || true
            lscpu -p=CPU,CORE,SOCKET
        } > "$results/machine.txt"
        cargo test --locked --all-features --test options
        cargo build --locked --release --features tokio --example compare
        cd experiments/http
        python3 -B -m unittest
        cargo test --locked
        cargo build --locked --release
        case "$(uname -m)" in
            x86_64) release=amd64 ;;
            aarch64) release=arm64 ;;
            *) exit 2 ;;
        esac
        curl --retry 3 -fsSL "https://github.com/hatoo/oha/releases/download/v1.5.0/oha-linux-$release" -o target/oha
        chmod +x target/oha
        for s in traffic jobs client server
        do
            python3 -B -m wide.runner "$s" 261227321 "target/$s-smoke.jsonl" --smoke
        done
        ;;
    proxy-build)
        cd experiments/http
        curl --retry 3 -fsSL https://static.crates.io/crates/pingora-runtime/pingora-runtime-0.9.1.crate -o target/runtime.crate
        python3 -B proxy/build.py target/runtime.crate
        python3 -B -m wide.runner proxy 261227321 target/proxy-smoke.jsonl --smoke
        ;;
    server|traffic|client|jobs|proxy)
        cd experiments/http
        python3 -B -m wide.runner "$1" "$2" "$results/$1-$2.jsonl"
        ;;
    *) echo 'expected build, proxy-build, or a stage and seed' >&2; exit 2 ;;
esac
