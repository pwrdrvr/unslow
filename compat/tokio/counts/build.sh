#!/usr/bin/env bash
# Run from the current repository root. Use an empty scratch path on Linux.
set -euo pipefail
root=$PWD
d=$root/compat/tokio/counts
before=7c3cc1c9907cb40cc25ed0c3711d14ae51a6ff69
after=4c3184275e28175ab7ab2d38bf4dde12d6d5c9ca
out=$(realpath -m "$1")
tokio=$(realpath "$2")
mkdir "$out"
unset RUSTFLAGS CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
export_tree() {
    mkdir -p "$2"
    git -C "$root" archive "$1" Cargo.toml Cargo.lock src tests examples | tar xf - -C "$2"
    if [[ "$1" == "$after" ]]; then
        (cd "$2" && sha256sum --quiet -c "$d/tree.sha256")
    fi
}
export_tree "$before" "$out/app"
python3 -B "$d/../stage.py" --git "$tokio" "$out/tree" --runtime "$out/app"
(
    cd "$out/tree"
    export RUSTFLAGS="--cfg tokio_unstable"
    for arm in stock before after; do
        pkg=parity-owner
        if [[ "$arm" == stock ]]; then pkg=parity-stock; fi
        if [[ "$arm" == after ]]; then
            export_tree "$after" "$out/app"
            cargo clean --release -p unslow
        fi
        cargo build --locked --release --example scheduler_counts -p "$pkg"
        cp target/release/examples/scheduler_counts "$out/$arm"
        objdump -Cd --no-show-raw-insn "$out/$arm" |
            python3 -B "$d/assembly.py" "$root/scripts" > "$out/$arm-asm.csv"
    done
)
for arm in before after; do
    (
        export_tree "${!arm}" "$out/observe-$arm"
        cd "$out/observe-$arm"
        cp "$d/observer.rs" examples/
        cargo build --locked --release --example observer
        cp target/release/examples/observer "$out/$arm-observer"
    )
done
(cd "$out" && sha256sum stock before after before-observer after-observer)
