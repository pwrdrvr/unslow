#!/usr/bin/env bash
# From the checkout root on Linux, one stage at a time. Use a clean target/platform.
set -euo pipefail
export LC_ALL=C CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
base=0d2741400cc1c0da557cff2ebde2a12e4c2c1458
after=bf21eb79e9729d6decc4035cd8683afb93454c68
out=target/native-results
work=target/platform
bin=$work/bin
mkdir -p "$out"
stage() {
    test ! -e "$work"
    git diff --quiet "$base" "$after" -- Cargo.lock Cargo.toml examples
    mkdir -p "$bin"
    for arm in base after; do
        d=$work/$arm
        mkdir "$d"
        git archive "${!arm}" Cargo.lock Cargo.toml src examples tests | tar xf - -C "$d"
        cp experiments/admission/requests.rs experiments/peers/peers.rs "$d/examples/"
        git apply --directory="$d" experiments/peers/exchanges.patch
    done
    python3 - "$work/after/examples" <<'PY'
import sys
from pathlib import Path
d = Path(sys.argv[1])
p = d / 'peers.rs'
s = p.read_text()
if s.count('let home = 0_u64;') != 1 or s.count('.worker_threads(workers)') != 1:
    raise SystemExit("unexpected application")
s = s.replace("let home = 0_u64;", "let home = after.peer_moves - before.peer_moves;")
p.write_text(s)
(d / "disabled.rs").write_text(s.replace(".worker_threads(workers)",
                                        ".worker_threads(workers).peer_recovery(false)"))
PY
}
inspect() {
    objdump -Cd --no-show-raw-insn "$1" >"$work/$2.asm"
    python3 -B scripts/inspect_native.py <"$work/$2.asm" >"$out/$2.csv"
    test "$(wc -l <"$out/$2.csv")" -gt 1
}
case "$1" in
stage) stage ;;
primary)
    stage
    {
        git rev-parse HEAD "$base" "$after"
        rustc --version --verbose
        cargo --version
        python3 --version
        uname -srm
        . /etc/os-release
        echo "$PRETTY_NAME"
        lscpu | grep -E '^(Architecture|CPU\(s\)|Model name|Thread\(s\) per core|Core\(s\) per socket|Vendor ID|Socket\(s\)|NUMA node\(s\)|L[123].*cache|Hypervisor vendor):'
        lscpu -p=CPU,CORE,SOCKET,NODE | grep -v '^#'
        if test -f /sys/fs/cgroup/cpu.max; then cat /sys/fs/cgroup/cpu.max; fi
        grep '^Cpus_allowed_list:' /proc/self/status
    } >"$out/machine.txt"
    python3 -B scripts/test_bench.py
    (
        cd "$work/after"
        cargo build --release --features tokio --locked --example compare --example rescue --example calibrate
        cp target/release/examples/{compare,rescue,calibrate} ../bin/
        cargo test --locked --release --all-features -- --test-threads=1 >tests.log 2>&1 || { tail -60 tests.log; exit 1; }
        grep 'test result:' tests.log >../../native-results/tests.txt
    )
    sha256sum "$bin"/{compare,rescue,calibrate} >>"$out/machine.txt"
    "$bin/calibrate" >"$out/calibrate.csv"
    "$bin/rescue" 100 >"$out/rescue.csv"
    inspect "$bin/compare" generic
    python3 -B scripts/bench.py --binary "$bin/compare" --repeat 6 --cpus 1 4 8 --out "$out/all.csv" >"$out/summary.txt"
    ;;
affinity)
    test ! -f "$out/affinity.txt"
    for n in 1 4 8; do
        mask=$(lscpu -p=CPU,CORE,SOCKET | awk -F, -v n="$n" '!/^#/ && !seen[$3 FS $2]++ && count<n {printf "%s%s",count?",":"",$1; count++} END{print ""; if(count<n)exit 1}')
        echo "$n $mask" >>"$out/affinity.txt"
        taskset -c "$mask" python3 -B scripts/bench.py --binary "$bin/compare" --cpus "$n" --repeat 6 --out "$out/pinned-$n.csv"
    done
    ;;
changes)
    (cd "$work/base"; cargo build --release --features tokio --locked --example compare)
    cp "$work/base/target/release/examples/compare" "$bin/base-compare"
    sha256sum "$bin/base-compare" >"$out/before.txt"
    inspect "$bin/base-compare" previous
    python3 -B scripts/pair.py "$bin/base-compare" "$bin/compare" --cpus 1 4 8 --repeat 6 \
        --profiles chain compute fanout yield inject echo skew >"$out/changes.csv"
    ;;
admission)
    for arm in base after; do
        (cd "$work/$arm"; cargo build --release --features full --locked --example requests --example peers)
        cp "$work/$arm/target/release/examples/requests" "$bin/$arm-requests"
    done
    sha256sum "$bin/"*-requests >"$out/requests.txt"
    python3 -B experiments/admission/cases.py --platform --bin "$bin" "$out/requests.csv" >"$work/requests-report.csv"
    ;;
peers)
    (cd "$work/after"; cargo build --release --features full --locked --example disabled)
    cp "$work/base/target/release/examples/peers" "$bin/base-peers"
    cp "$work/after/target/release/examples/peers" "$bin/on-peers"
    cp "$work/after/target/release/examples/disabled" "$bin/off-peers"
    sha256sum "$bin/"*-peers >"$out/peers.txt"
    PYTHONPATH=experiments/peers python3 -B - "$bin" "$out/peers.csv" <<'PY'
import pairs, exchanges, sys
from pathlib import Path
labels = ("base", "off", "on")
pairs.run(Path(sys.argv[1]), Path(sys.argv[2]), labels, exchanges.CELLS)
pairs.report(Path(sys.argv[2]), labels, exchanges.CELLS)
PY
    ;;
native)
    (cd "$work/after"; CARGO_TARGET_DIR="$PWD/target/native" RUSTFLAGS="-Ctarget-cpu=native" \
        cargo build --locked --release --features tokio --example compare)
    inspect "$work/after/target/native/release/examples/compare" native
    sha256sum "$work/after/target/native/release/examples/compare" >"$out/native.txt"
    ;;
*) echo "Stages in order: primary affinity changes admission peers native. Use stage alone to inspect sources." >&2; exit 1 ;;
esac
