#!/usr/bin/env bash
# Invoke from the repository root. "--stage" prepares sources without compiling.
set -euo pipefail
revision=d5813d4e1e66a487f7137e9ae08d83028ce4e878
study=experiments/peers
out=${1:-target/peers}
arms=(base rejoin parks)
if [[ ${3:-} == --exchanges ]]; then
    arms=(base parks replies linked)
fi
case "$out" in
    /*|*..*) echo "choose a new relative path inside the checkout" >&2; exit 1 ;;
esac
test ! -e "$out"
mkdir -p "$out/bin"
for tag in "${arms[@]}"; do
    dest=$out/$tag
    mkdir "$dest"
    git archive "$revision" Cargo.lock Cargo.toml src examples tests | tar xf - -C "$dest"
    cp "$study/peer_progress.rs" "$dest/tests/"
    cp "$study/peers.rs" "$dest/examples/"
    if [[ ${3:-} == --exchanges ]]; then
        git apply --directory="$dest" "$study/exchanges.patch"
    fi
    if [[ $tag != base ]]; then
        if [[ $tag == linked ]]; then
            git apply --directory="$dest" "$study/replies.patch"
        fi
        git apply --directory="$dest" "$study/$tag.patch"
        python3 - "$dest/examples/peers.rs" "$tag" <<'PY'
from pathlib import Path
import sys
file = Path(sys.argv[1])
source = file.read_text()
line = 'let home = 0_u64;'
if source.count(line) != 1:
    raise SystemExit('counter placeholder')
counter = "peer_moves" if sys.argv[2] == "linked" else "home_wakes"
file.write_text(source.replace(line, f'let home = after.{counter} - before.{counter};'))
PY
    fi
    if [[ ${2:-} == --stage ]]; then continue; fi
    (
        export CARGO_INCREMENTAL=0
        export CARGO_TARGET_DIR="$PWD/$out/build-$tag"
        cd "$dest"
        cargo test --locked --all-features
        cargo clippy --locked --all-targets --all-features -- -Dwarnings
        cargo test --locked --release --all-features --test peer_progress -- --nocapture --test-threads=1
        cargo build --locked --release --features full --example peers
        cp "$CARGO_TARGET_DIR/release/examples/peers" "../bin/$tag-peers"
    )
    if [[ -n ${4:-} ]]; then
        # These use the original, unedited Tokio scheduler application.
        python3 -B compat/tokio/stage.py "$4" "$out/client-$tag" --runtime "$dest"
        (
            cd "$out/client-$tag"
            CARGO_INCREMENTAL=0 RUSTFLAGS='--cfg tokio_unstable' cargo build --locked \
                --release -p parity-owner --example scheduler_probe
            cp target/release/examples/scheduler_probe "../bin/$tag-probe"
        )
    fi
done
if [[ ${2:-} != --stage ]]; then
    sha256sum "$out"/bin/* > "$out"/sha256
    need=${#arms[@]}
    if [[ -n ${4:-} ]]; then need=$((need * 2)); fi
    test "$(cut -d' ' -f1 "$out/sha256" | sort -u | wc -l)" -eq "$need"
    cat "$out/sha256"
fi
