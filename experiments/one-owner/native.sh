#!/usr/bin/env bash
# Run after build.sh NEW_DIRECTORY prepare or build.
set -euo pipefail
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_TARGET_DIR
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
d=$PWD/experiments/one-owner
w=$(cd "$1" && pwd)
out=$w/native
mkdir "$out"
for a in base armed flag both;do
    source=$a
    manifest="$d/$a.sha256"
    if [[ $a == base ]];then
        source=old
        manifest="$d/../roots/runtime.sha256"
    fi
    (cd "$w/src-$source"; sha256sum --quiet -c "$manifest")
    app="$out/$a"
    mkdir -p "$app/src/shared"
    cp "$w/src-$source/examples/shared/usage.rs" "$app/src/shared/"
    cp "$d/native.lock" "$app/Cargo.lock"
    # Remove the optional setup. The consumer declares no Tokio feature.
    sed -e 's/let mut b = unslow/let b = unslow/' \
        -e '/#\[cfg(feature = "rt")\]/d' -e '/b.separate_driver(true).enable_all();/d' \
        "$d/others.rs" > "$app/src/main.rs"
    cat >"$app/Cargo.toml" <<EOF
[package]
name = "caller-check"
version = "0.1.0"
edition = "2024"
publish = false

[dependencies]
unslow = { path = "../../src-$source", default-features = false }
libc = "=0.2.192"

[profile.release]
codegen-units = 1
EOF
    (
        cd "$app"
        cargo build --locked --release -q
        cargo tree -e normal --locked --prefix none --format '{p}' | cut -d' ' -f1,2 | sort > "$out/$a.txt"
        cmp "$d/native.lock" Cargo.lock
        cmp "$out/base/src/main.rs" src/main.rs
        cp target/release/caller-check "$out/wait-$a"
    )
done
(cd "$out"; sha256sum wait-{base,armed,flag,both} > wait.sha256)
python3 -B "$d/native.py" "$out" --measure
