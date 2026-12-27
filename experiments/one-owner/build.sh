#!/usr/bin/env bash
# Run at the Unslow repository root with a new destination.
set -euo pipefail
if [[ $# -ne 2 || ( $2 != prepare && $2 != build ) ]]; then
    echo 'usage: bash experiments/one-owner/build.sh NEW_DIRECTORY prepare|build' >&2
    exit 2
fi
mkdir "$1"
w=$(cd "$1" && pwd)
d=$PWD/experiments/one-owner
old=75b9eb50f691c14e3b0e651ffc093d03fe2234c2
new=26ab6fb2947576c158a9b78af6d94113630c4893
export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
unset CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS RUSTFLAGS

for a in old sole single armed flag both; do
    src="$w/src-$a"
    mkdir "$src"
    case "$a" in
        old|sole|single) revision=$old ;;
        *) revision=$new ;;
    esac
    git archive "$revision" Cargo.lock Cargo.toml src tests examples | tar xf - -C "$src"
    (
        cd "$src"
        manifest="$d/$a.sha256"
        case "$a" in
            old) manifest="$d/../roots/runtime.sha256" ;;
            both) ;;
            *) gzip -dc "$d/$a.patch.gz" | patch -s -p1 ;;
        esac
        sha256sum --quiet -c "$manifest"
        examples=()
        case "$a" in
            old|sole|single)
                cp "$d/../admission/requests.rs" "$d/post.rs" examples/
                examples+=(--example requests --example post --example compare)
                ;;
            both) examples+=(--example compare) ;;
        esac
        case "$a" in
            old|armed|flag|both)
                python3 -B "$d/modes.py" --prepare "$d/../admission/requests.rs" examples/modes.rs
                cp "$d/others.rs" examples/
                examples+=(--example modes --example others)
                ;;
        esac
        if [[ $2 == prepare ]]; then exit 0; fi
        export CARGO_TARGET_DIR="$w/lib-$a"
        bin="$CARGO_TARGET_DIR/release/examples"
        cargo build --release --locked --features tokio "${examples[@]}"
        sha256sum --quiet -c "$manifest"
        if [[ -f examples/requests.rs ]]; then
            cp "$bin/requests" "$w/$a-requests"
            cp "$bin/post" "$w/$a-post"
            cp "$bin/compare" "$w/$a-compare"
            objdump -Cd --no-show-raw-insn "$bin/requests" |
                python3 -B "$d/../admission/sites.py" > "$w/$a-requests.csv"
        fi
        if [[ -f examples/modes.rs ]]; then
            variant=$a
            if [[ $a == old ]]; then
                variant=base
                cp "$bin/modes" "$w/modes"
            fi
            cp "$bin/modes" "$w/$variant"
            cp "$bin/others" "$w/wait-$variant"
            if [[ $variant == base || $variant == both ]]; then
                cp "$bin/compare" "$w/pool-$variant"
                objdump -Cd --no-show-raw-insn "$bin/modes" |
                    python3 -B "$d/linked.py" > "$w/$variant-root.csv"
            fi
        fi
    )
done
for a in armed flag both;do cmp "$w/src-old/examples/modes.rs" "$w/src-$a/examples/modes.rs";done
if [[ $2 == prepare ]];then exit 0;fi
(
    cd "$w"
    sha256sum {old,sole,single}-{requests,post,compare} > submissions.sha256
    sha256sum base armed flag both > executables.sha256
    sha256sum wait-{base,armed,flag,both} > wait.sha256
    sha256sum pool-{base,both} > pool.sha256
)
