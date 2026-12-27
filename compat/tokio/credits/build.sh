#!/usr/bin/env bash
# Invoke from the root of this checkout. Export patches into a new directory.
set -euo pipefail
root=$PWD
study=$root/compat/tokio/credits
base=d35fe5834522fb858aa7d984c48ba58bc67aaee2
mkdir "$1"
out=$(cd "$1" && pwd)
export PYTHONDONTWRITEBYTECODE=1 CARGO_INCREMENTAL=0
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS
for name in base move driver both restart adapt; do
    dest="$out/$name"
    mkdir "$dest"
    git archive "$base" Cargo.toml Cargo.lock src tests examples | tar xf - -C "$dest"
    # The second experiment added the 128-credit recovery test. Keep
    # the original set for the four fixed-budget experiments.
    if [[ "$name" == restart || "$name" == adapt ]]; then
        cp "$study/wake_paths.rs" "$dest/tests/"
    else
        head -n 136 "$study/wake_paths.rs" > "$dest/tests/wake_paths.rs"
    fi
    git show a49dc76132aa7f30d100ccb6c79a67dcdded7876:tests/reserve_layout.rs > "$dest/tests/reserve_layout.rs"
    (
        cd "$dest"
        if [[ "$name" == driver || "$name" == both ]]; then
            patch -s -p1 < "$study/driver.patch"
        fi
        if [[ "$name" != base && "$name" != driver ]]; then
            patch -s -p1 < "$study/move.patch"
        fi
        if [[ "$name" == restart || "$name" == adapt ]]; then
            patch -s -p1 < "$study/$name.patch"
        fi
    )
done
(cd "$out" && sha256sum -c "$study/runtime.sha256")
if [[ "$2" == "--prepare-only" ]]; then exit 0; fi
tokio=$(cd "$2" && pwd)
for name in base move driver both restart adapt; do
    dest="$out/$name"
    (
        cd "$dest"
        cargo test --locked --all-features
    )
    python3 -B "$study/../stage.py" --git "$tokio" "$out/tree-$name" --runtime "$dest"
    (
        cd "$out/tree-$name"
        export RUSTFLAGS="--cfg tokio_unstable" CARGO_TARGET_DIR="$out/link"
        cargo clean --release -p unslow
        cargo build --locked --release --example scheduler_probe -p parity-owner
        cp "$out/link/release/examples/scheduler_probe" "$out/$name-probe"
        objdump -Cd --no-show-raw-insn "$out/$name-probe" |
            python3 -B "$study/count.py" "$root/scripts" > "$out/$name-asm.csv"
    )
done
