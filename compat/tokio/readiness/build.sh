#!/usr/bin/env bash
# From the root of the Unslow checkout, with a new output directory.
set -euo pipefail
root=$PWD
d=$root/compat/tokio/readiness
ref=454db4c549ca49aea7d9b50f2525a300585a02ea
mkdir "$1"
w=$(cd "$1" && pwd)
export PYTHONDONTWRITEBYTECODE=1 CARGO_INCREMENTAL=0
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
for arm in base owed remote; do
    mkdir "$w/$arm"
    git archive "$ref" Cargo.toml Cargo.lock src tests examples | tar xf - -C "$w/$arm"
    (
        cd "$w/$arm"
        sha256sum --quiet -c "$root/experiments/coordinator/combined.sha256"
        if [[ "$arm" != base ]]; then
            patch -s -p1 < "$d/$arm.patch"
        fi
        cp "$d/order.rs" "$d/duo.rs" examples/
    )
done
(cd "$w" && sha256sum -c "$d/variants.sha256")
if [[ "$2" == --prepare-only ]]; then exit 0; fi
tokio=$(cd "$2" && pwd)
mkdir "$w/order" "$w/duo"
for arm in base owed remote; do
    (
        cd "$w/$arm"
        # The roots are separate checkouts of the same package/version.
        # Never let one reuse another's local crate or example executable.
        export CARGO_TARGET_DIR="$w/runtime-$arm"
        for check in order duo; do
            cargo build --locked --release --example "$check" --all-features
            cp "$CARGO_TARGET_DIR/release/examples/$check" "$w/$check-$arm"
            timeout 45 "$w/$check-$arm" > "$w/$check/$arm.csv"
        done
        if [[ "$arm" == remote ]]; then
            cargo clippy --locked --all-features --all-targets -- -D warnings
            cargo test --locked --release --all-features
        fi
    )
    if [[ "$arm" != owed ]]; then
        python3 -B "$d/../stage.py" --git "$tokio" "$w/tree-$arm" --runtime "$w/$arm"
    fi
done
python3 -B "$d/order.py" "$w"
export RUSTFLAGS="--cfg tokio_unstable"
for arm in stock base remote; do
    client=owner
    tree=$arm
    if [[ "$arm" == stock ]]; then client=stock; tree=base; fi
    (
        cd "$w/tree-$tree"
        export CARGO_TARGET_DIR="$w/link-$arm"
        cargo build --locked --release --example scheduler_wait --example scheduler_probe -p "parity-$client"
        for name in wait probe; do
            cp "$CARGO_TARGET_DIR/release/examples/scheduler_$name" "$w/$name-$arm"
        done
    )
done
CARGO_TARGET_DIR="$w/link-base" bash "$d/placement.sh" "$w"
for arm in base remote; do
    objdump -Cd --no-show-raw-insn "$w/probe-$arm" |
        python3 -B "$root/scripts/inspect_native.py" > "$w/asm-$arm.csv"
done
(
    cd "$w"
    sha256sum order-{base,owed,remote} duo-{base,owed,remote} \
        probe-{base,remote,stock} wait-{base,remote,stock,threshold,reader,both} > rebuilt.sha256
    test "$(cut -d' ' -f1 rebuilt.sha256 | sort -u | wc -l)" = 15
    cat rebuilt.sha256
)
