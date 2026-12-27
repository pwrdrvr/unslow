# Reducing reactor work when several tasks yield

The [setup-only comparison](DRIVER.md) exposed an expensive interaction.
A task which woke itself surrendered the entire caller-owned queue to
the Tokio reactor, even if dozens of siblings were ready. With 64 jobs
yielding eight times per round, the process made more than half a million
epoll calls. **A yield can let other ready children run first.** This
change reduced timed CPU per operation by 73% for yield and 67% for a
manual wake. Both still cost more than Tokio.

## Bound the extra turns

The caller's adapter still polls one task per turn. On the first
self-wake it counts other runnable tasks already on the queue. It then
allows that many additional dispatches before explicitly yielding to
Tokio. Later arrivals cannot extend this window. With an empty queue
the yield is immediate. Every child returns to the queue before the
caller may leave, and Tokio can run I/O sooner at its own event
interval. The [tests](../../tests/turns.rs) check 1, 24 and 128
siblings at intervals 1, 6 and the default, plus a sibling that adds
1,000 more tasks.

This applies to a caller driving the reactor. It leaves pool scheduling,
the independent driver, the API and the task wake protocol alone.

## Isolated comparison

Six permutations per workload rotate the old executable, the change in
isolation and a Tokio 1.55.0 control. All three use the same
[one-driver setup](one_driver.rs) on the original `50f229db` probe.
These are full rounds on an eight-vCPU Linux guest using one application
worker, with Rust 1.97.1. CPU covers the timed workload. Values in
nanoseconds are separate medians per operation. Changes are medians
of six paired percentage changes against the earlier Unslow build.

| Work | Before, CPU ns | After, CPU ns | Tokio, CPU ns | CPU change | p99 change | p99.9 change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Yield | 6,557 | 1,823 | 1,016 | −72.7% | −75.6% | −75.9% |
| Manual wake | 6,847 | 2,243 | 788 | −67.2% | −71.9% | −67.3% |
| Mutex | 2,029 | 1,901 | 1,447 | −1.7% | −4.4% | −2.9% |
| TCP | 11,005 | 10,865 | 10,741 | −0.7% | +8.5% | −6.2% |
| Unix stream | 5,013 | 4,945 | 4,773 | −0.4% | +0.5% | +14.4% |
| Chain | 1,239 | 1,265 | 684 | +1.5% | +1.1% | −0.1% |
| Timer | 2,024 | 2,215 | 1,356 | +8.4% | −0.4% | −0.5% |
| Lanes | 572 | 577 | 339 | +1.6% | +1.3% | −0.5% |

CPU, elapsed, p99 and p99.9 improved in every yield and manual-wake pair.
The controls are mixed. In particular, timer CPU got worse in five of
six pairs. Two of the 144 process windows had guest steal ticks. All
rows are included.

Separate `strace -f -c` replays used 1,000 rounds per case, verifying
operation and sample counts. Over 64,000 measured operations the **whole
process**, including setup and shutdown, made 514,001 → 18,002
`epoll_wait` calls on yield (Tokio 13,002) and 514,002 → 18,002 on
manual wake (Tokio 9,461). Chain stayed at 84 in every build.
The untraced whole-process median system time for yield fell from
63.0 ms to 4.5 ms. User time fell from 367 to 115 ms. No timings from
traced processes enter the table.

[Raw launches](results/turns/probes.jsonl.gz) ·
[Complete changes and ranges](results/turns/table.csv) ·
[Syscalls](results/turns/calls.csv) ·
[Executable digests](results/turns/programs.json) ·
[197 test programs](results/turns/tests.jsonl.gz)

The [case-level replay](turns.py) compares every test name, result,
target and inventory count to the original Unslow run. The 1,543
passes, 12 failures and two timeouts were identical. These are the
[known exceptions](README.md#all-14-differences). The two new turn tests
are separate.

## Repeat with both reactor changes

The [second change](../../experiments/caller/README.md#can-we-drop-the-pool-signal-on-an-idle-caller)
skips a redundant worker notification when the sole Tokio adapter
has already parked its waker. Repeating the same 144 launches with both
changes reduced yield and manual-wake CPU by 72.1% and 72.8%. The
corresponding p99 changes were −69.2% and −71.0%. Timer CPU was up
4.3% and Unix stream CPU up 4.3%. All rows are retained, including
26 windows with guest steal ticks. This is a separate series against
the same baseline. The two series cannot measure the isolated effect
of changing just the notification.

Both self-wake programs produced 18,002 epoll calls again. The timer
trace fell from 1,010 futex calls to nine. Tokio still used about half
the CPU per operation on both yield and manual wake. Its yield process
had a median 5.5 ms system and 63.9 ms user time, compared with
5.5 ms system and 126.3 ms user on Unslow.

The [test inventory](results/reactor/tests.jsonl.gz) matched at the
individual case level. Seven independent engine-identity checks passed,
as did 97 default, 126 Tokio-feature and 136 all-feature tests, the
last in both debug and release. The caller, clock and turn suites each
passed 80 additional release runs.

[Repeat launches](results/reactor/probes.jsonl.gz) ·
[All deltas](results/reactor/table.csv) · [Traces](results/reactor/calls.csv) ·
[Digests](results/reactor/programs.json)

## Replay

Use the pinned source directory from the [compatibility setup](README.md).
Both saved manifests contain the source and executable SHA-256 digests.
The replay reconstructs the two edited clients. Use a trusted local copy
of the upstream source since replay imports its measurement checks.

```sh
u=compat/tokio
src=target/parity/source
for d in "$u/results/turns" "$u/results/reactor"; do
    python3 -B "$u/turns.py" check-tests --data "$d/tests.jsonl.gz"
    python3 -B "$u/turns.py" report --source "$src" --before "$u/results/driver" \
        --after "$d" --data "$d/probes.jsonl.gz" | diff -u "$d/table.csv" -
done
```

To compare fresh builds on Linux, use `0d27414` as the earlier runtime.
Build both clients with the same runner, lock and compiler. Use the
revision `f7b0024` for the isolated change. Run `audit.py`
with `--arms owner --timeout 30` on the new tree to check test coverage.
It exits nonzero for the retained failures. Use `check-tests` on the
resulting `cases.jsonl`.

```sh
mkdir -p target/turn-base
git archive 0d27414 src examples tests Cargo.toml Cargo.lock | tar xf - -C target/turn-base
python3 -B "$u/driver.py" build "$src" target/old --runtime target/turn-base
python3 -B "$u/driver.py" build "$src" target/new
python3 -B "$u/turns.py" collect --source "$src" --before target/old \
    --after target/new --data target/turns.jsonl >target/changes.csv
python3 -B "$u/turns.py" trace --source "$src" --before target/old \
    --after target/new >target/calls.csv
```
