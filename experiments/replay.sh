#!/usr/bin/env bash
# Build the historical admission and peer policy arms, isolated from main.
# bash experiments/replay.sh {peers|admission} target/new {stage|build} [TOKIO_SOURCE]
set -euo pipefail
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
study=$1 dest=$2 mode=$3 upstream=${4:-}
case "$study" in
    peers) arms=(base linked strict compact) ;;
    admission) arms=(base external ramp pairs bit both) ;;
    *) echo 'expected peers or admission' >&2; exit 2 ;;
esac
case "$dest" in
    /*|*..*|"") echo 'choose a new relative path' >&2; exit 2 ;;
esac
[[ "$mode" = stage || "$mode" = build ]]
test ! -e "$dest"
mkdir -p "$dest/bin"
bin=$PWD/$dest/bin
root=d5813d4e1e66a487f7137e9ae08d83028ce4e878
for arm in "${arms[@]}"; do
    d=$dest/$arm
    mkdir "$d"
    git archive "$root" Cargo.lock Cargo.toml src tests examples | tar xf - -C "$d"
    patches=()
    case "$arm" in
        base) ;;
        both) patches=(bit pairs) ;;
        linked) patches=(replies linked) ;;
        compact) patches=(strict compact) ;;
        *) patches=("$arm") ;;
    esac
    if [[ "$study" = peers ]]; then
        cp experiments/peers/peer_progress.rs "$d/tests/"
        cp experiments/peers/peers.rs "$d/examples/"
        git apply --directory="$d" experiments/peers/exchanges.patch
        if [[ "$arm" != base ]]; then
            python3 - "$d/examples/peers.rs" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
s = p.read_text()
if s.count("let home = 0_u64;") != 1:
    raise SystemExit("missing metric")
p.write_text(s.replace("let home = 0_u64;", "let home = after.peer_moves - before.peer_moves;"))
PY
        fi
        if [[ $arm = strict || $arm = compact ]]; then
            # These trials used the later compare CLI with the same work loop.
            git archive 0d2741400cc1c0da557cff2ebde2a12e4c2c1458 examples | tar xf - -C "$d"
        fi
        app=peers
    else
        cp experiments/admission/requests.rs "$d/examples/"
        app=requests
    fi
    for patch in "${patches[@]}"; do
        git apply --directory="$d" "experiments/$study/$patch.patch"
    done
    if [[ "$mode" = stage ]]; then continue; fi
    (
        cd "$d"
        cargo test --locked --all-features
        cargo build --locked --release --features full --example "$app"
        cp "target/release/examples/$app" "$bin/$arm-$app"
        cargo build --locked --release --features tokio --example compare
        cp target/release/examples/compare "$bin/$arm-compare"
    )
    if [[ $study = peers && $arm = base ]]; then
        d=$dest/base-cli
        mkdir "$d"
        git archive 0d2741400cc1c0da557cff2ebde2a12e4c2c1458 Cargo.lock Cargo.toml src examples | tar xf - -C "$d"
        (
            cd "$d"
            cargo build --locked --release --features tokio --example compare
            cp target/release/examples/compare "$bin/base-cli-compare"
        )
    fi
    if [[ "$study" = admission ]]; then
        objdump -d --demangle --no-show-raw-insn "$bin/$arm-requests" |
            python3 -B experiments/admission/sites.py >"$dest/$arm-asm.csv"
        case "$arm" in base|external|ramp) ;; *) continue ;; esac
    fi
    if [[ -n "$upstream" ]]; then
        tree=$dest/client-$arm
        python3 -B compat/tokio/stage.py "$upstream" "$tree" --runtime "$d"
        (
            cd "$tree"
            opts=(--example scheduler_probe)
            if [[ "$study" = admission ]]; then opts+=(--bench rt_multi_threaded); fi
            RUSTFLAGS='--cfg tokio_unstable' cargo build --locked --release -p parity-owner "${opts[@]}" \
                --message-format=json >artifacts.jsonl
            python3 - "$bin" "$arm" "$study" <<'PY'
from pathlib import Path
import json, shutil, sys
out, arm, study = sys.argv[1:]
want = {"scheduler_probe": "probe"}
if study == "admission":
    want["rt_multi_threaded"] = "criterion"
with open("artifacts.jsonl") as f:
    for item in map(json.loads, f):
        if item.get("executable") and item["target"]["name"] in want:
            suffix = want.pop(item["target"]["name"])
            shutil.copy2(item["executable"], Path(out, f"{arm}-{suffix}"))
if want:
    raise SystemExit(f"missing {want}")
PY
        )
        if [[ $study = peers ]]; then
            objdump -d --demangle --no-show-raw-insn "$bin/$arm-probe" |
                python3 -B scripts/inspect_native.py >"$dest/$arm-asm.csv"
        fi
    fi
done
if [[ "$mode" = build ]]; then (cd "$bin"; sha256sum *) >"$dest/sha256"; fi
