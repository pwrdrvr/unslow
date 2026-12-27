# Sharing one lock between suspension and dequeue

**Rejected.** Keep the first registration on the task's ordinary suspend
path. Sharing its lock with the next dequeue added a second protocol for
wake, cancellation and shutdown, with no consistent CPU or latency benefit.

A [later set of four alternatives](copies/README.md) kept the two
critical sections separate and moved references between them.

## Hypothesis and implementation

A task returning `Pending` without a wake must remain alive even if its
future did not save a waker. On the first such wait, the home registry
takes an owning reference. Shortly afterwards the worker takes its own
queue lock to find its next task. Often those are the same mutex.

The [experimental patch](first-wait.patch) carries the worker's reference
and its exclusive right to finish suspension to that next lock. It can move
the reference into the home registry without an additional `Arc` clone.
On a concurrent wake or abort it must unlock and retry. If the runtime
closes, it must cancel outside the queue lock. Cross-owner, caller and
replacement paths keep the original protocol. All 146 release tests
passed in this experiment. No application should rely on the patch.

## Results

[All 360 processes](measurements.csv.gz) were run on one Linux x86-64
guest with eight virtual CPUs and Rust 1.97.1. Both builds used the
same release settings, Tokio feature, work loops, checksums and fixed
counts. Placement was unrestricted. The table gives medians of six
adjacent paired changes in alternating order, with no exclusions.

| Case | Budget | Pool | CPU/job | Rate | p99 | p99.9 | Pairs with lower CPU |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Chain | 1 | U1 | +4.8% | −4.5% | +13.1% | +12.9% | 1/6 |
| Chain | 1 | U4 | −7.3% | +7.5% | −14.2% | −12.4% | 5/6 |
| Chain | 4 | U1 | −6.6% | +5.9% | −5.1% | −16.5% | 5/6 |
| Chain | 4 | U4 | +2.6% | −2.1% | +0.3% | +1.4% | 3/6 |
| Chain | 8 | U1 | −2.2% | −12.1% | +11.0% | +7.8% | 3/6 |
| Chain | 8 | U4 | −1.0% | +5.5% | −4.2% | −2.5% | 4/6 |
| Yield | 4 | U4 | +21.8% | −11.6% | +11.1% | +1.1% | 0/6 |

Yield is a negative control. A plain self-wake should avoid dormant
registration. Code layout and dispatch changed too, so the cost of the
extra interface cannot be isolated from these runs. The guest recorded
127 steal ticks out of 24,669 total, with at least one in 108 processes.
The effect of other load and scheduling variation is unresolved.

The linked [before](before.csv) and [after](after.csv) instruction counts
illustrate an inspection pitfall. The new `Runnable::run` is a small
wrapper. Most work moved to `run_and_wait` outside the inspected symbol
list. A smaller wrapper gives no estimate of the dynamic operations saved.

## Reproduce

From the repository root, `python3 -B experiments/registration/replay.py`
validates order, jobs and checksums, then prints all 30 settings. To
rebuild on a dedicated Linux guest, choose a fresh output directory.

```sh
set -e
rev=bf21eb79e9729d6decc4035cd8683afb93454c68
d=target/first-wait
mkdir -p target
mkdir "$d" "$d/base" "$d/after"
unset CARGO_TARGET_DIR RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
export CARGO_INCREMENTAL=0
for b in base after; do
    git archive "$rev" Cargo.toml Cargo.lock src tests examples | tar xf - -C "$d/$b"
    if [ "$b" = after ]; then
        git apply --directory="$d/$b" experiments/registration/first-wait.patch
        (cd "$d/$b" && cargo test --locked --release --all-features)
    fi
    (cd "$d/$b" && cargo build --locked --release --features tokio --example compare)
    cp "$d/$b/target/release/examples/compare" "$d/$b.exe"
    objdump -Cd --no-show-raw-insn "$d/$b.exe" | python3 -B scripts/inspect_native.py >"$d/$b.csv"
done
python3 -B scripts/pair.py "$d/base.exe" "$d/after.exe" --cpus 1 4 8 --profiles chain compute yield fanout inject --repeat 6 >"$d/pairs.csv"
python3 -B experiments/registration/replay.py "$d/pairs.csv"
```
