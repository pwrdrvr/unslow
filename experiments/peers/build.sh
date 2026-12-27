#!/usr/bin/env bash
# Invoke from the repository root. "--stage" prepares sources without compiling.
set -euo pipefail
revision=d5813d4e1e66a487f7137e9ae08d83028ce4e878
study=experiments/peers
out=${1:-target/peers}
case "$out" in
    /*|*..*) echo "choose a new relative path inside the checkout" >&2; exit 1 ;;
esac
test ! -e "$out"
mkdir -p "$out/bin"
for tag in base rejoin parks; do
    dest=$out/$tag
    mkdir "$dest"
    git archive "$revision" Cargo.lock Cargo.toml src examples tests | tar xf - -C "$dest"
    cp "$study/peer_progress.rs" "$dest/tests/"
    cp "$study/peers.rs" "$dest/examples/"
    if [[ $tag != base ]]; then
        git apply --directory="$dest" "$study/$tag.patch"
        python3 - "$dest/examples/peers.rs" <<'PY'
from pathlib import Path
import sys
file = Path(sys.argv[1])
source = file.read_text()
line = 'let home = 0_u64;'
if source.count(line) != 1:
    raise SystemExit('counter placeholder')
file.write_text(source.replace(line, 'let home = after.home_wakes - before.home_wakes;'))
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
done
if [[ ${2:-} != --stage ]]; then
    sha256sum "$out"/bin/* > "$out"/sha256
    test "$(cut -d' ' -f1 "$out/sha256" | sort -u | wc -l)" -eq 3
    cat "$out/sha256"
fi
