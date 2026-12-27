# Which siblings should run first after a split?

**Keep the existing order.** A parent that consumes results in submission
order can run repeatedly as each of its children finishes on another
worker. We could sometimes remove most of those extra polls. The gains
changed with the order in which the application waited, the number of
available CPUs and even one extra child. The nine patches here remain
experiments. None changes the released runtime.

The measurements use [af56442](https://github.com/pwrdrvr/unslow/tree/af564420bda4599733a58326b24287c29e12b94d)
on an [eight-vCPU Linux x86-64 guest](host.txt). U1 assigns one worker
to each owner. U4 has three extra parked workers per owner. We pinned the
whole process to CPUs 0–3 or 0–7, respectively for four and eight owners.
The tests use a single client, so the producer issues every child in a
wave before it observes results. The main `skew` case checks 65,536
calculations in 128 waves of 512 children at 1,024 arithmetic rounds each.

## Why the producer matters

We timestamped submission, first poll, body completion and observation in
a [separate executable](instrument.py). It also marked each direct transfer
with the two queues still locked, just before activation. We verified
the child IDs and timestamp order during capture, then retained per-wave
worker spans. We did not retain the full per-child stream. The marks add
clock reads and synchronization. Use the uninstrumented runs below for
speed comparisons.

In the [initial traces](data/stock.jsonl.gz), the producer's worker
finished the last child in 764 of 768 waves with four owners and 708 of
768 with eight. At eight owners, 727 waves had seven distinct direct
recipients and exactly 64 children on every owner. In these waves the
median time from the first child entering to the last child finishing
on that worker was 165.55 µs on the producer and 88.51 µs across the
helpers. These spans include all intervening work and waits. Tokio had
the issuing thread finish last in 193 of its 768 eight-worker waves.

In a [second diagnostic](data/wakes.jsonl.gz) we counted wakes from a
running worker that actually entered `Lane::push`, distinguishing whether
the sending worker matched the destination owner. Each process has one
client and no other application traffic. These counters exclude duplicate
notifications and wakes folded into a still-running poll. A remote wake
does not imply a thread switch. The table shows medians over six processes
for wakes and 768 waves for times. Finish and observation are both relative
to the first submission of the wave.

| Owners | Policy | Local wakes | Remote wakes | Last body µs | Last observation µs |
| --- | --- | ---: | ---: | ---: | ---: |
| 4 | Base | 5,165 | 10,572 | 377.57 | 377.86 |
| 4 | Keep prefix, bounded | 14,029.5 | 2,177.5 | 330.04 | 330.45 |
| 8 | Base | 5,589.5 | 2,813 | 252.20 | 253.58 |
| 8 | Keep prefix, bounded | 8,451.5 | 83 | 178.04 | 243.63 |

At eight owners the bodies finished much sooner, but the caller still
had to consume the handles. Both variants finished the last child on the
producer in 721 waves. A change in the wake count alone would overstate
what the application gained.

## Timed experiments

Each row compares two arms in the same randomized block using
the original [workload](../../../examples/shared/work.rs). Values are
medians of per-block percentage changes versus that series' base. Negative
costs are better. The last column counts blocks where both CPU per job
and wall time fell. All rows in this table use U1 at width 512. The
[complete table](summary.csv) covers 352 comparisons, including reversed
and shuffled joins, U4, other widths, user and system time, switches,
polls and moves. Pairing is by block. Members of a block can be separated
by another arm in the rotation.

| Series | Change | Owners | CPU/job | Wall | p99 | p99.9 | Both lower |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Position | Retain first | 4 | −1.7% | −3.4% | −8.8% | −14.1% | 8/12 |
| Position | Retain prefix | 4 | −11.6% | −17.3% | −24.7% | −25.0% | 12/12 |
| Position | Retain prefix | 8 | −4.7% | −9.8% | −19.1% | −2.2% | 8/12 |
| Limit | Bounded prefix | 4 | −10.4% | −14.0% | −16.5% | −2.8% | 11/12 |
| Limit | Bounded prefix | 8 | −1.8% | −0.8% | +27.3% | +3.8% | 7/12 |
| Direction | Reverse block | 4 | −15.2% | −22.3% | −19.4% | +2.7% | 12/12 |
| Direction | Reverse block | 8 | −2.1% | −3.3% | +0.7% | +0.1% | 7/12 |
| Direction | Reverse octets | 8 | −2.2% | +2.8% | −1.9% | +5.9% | 5/12 |
| Waiter | Keep head | 4 | −15.0% | −22.8% | −9.2% | −17.2% | 6/8 |
| Waiter | Queue parent | 4 | −11.7% | −17.2% | +0.2% | −3.5% | 5/8 |
| Waiter | Queue parent | 8 | −1.6% | −1.4% | +9.9% | +12.3% | 4/8 |
| Size | Larger first offer | 4 | +8.0% | +9.2% | +29.0% | +4.6% | 0/8 |
| Size | Combined | 8 | −0.2% | −6.0% | −34.8% | +2.4% | 5/8 |

1. [Position](data/position.csv.gz) kept the first child (`first`) or
   an entire prefix (`tail`) on a producer repeating a recent group of
   ordinary-cost siblings. Keeping the first child alone did little.
   Continuing to send the newest tasks could leave the oldest waiting
   behind a producer that never returns.
2. [Limit](data/limit.csv.gz) capped prefix retention (`bounded`) by the
   measured width and the shorter of stall time and history. It requires a
   single unmixed producer and excludes FIFO-only operation. The added
   [tests](variants/bounded-tests.rs) cover expiration, mixed arrivals,
   growth, order and rescue. At 513 children and eight owners, p99.9 rose
   33.0%. The [alternative collection orders](controls.py) change both
   traversal and the validation index. They preserve job IDs and checksums.
3. [Direction](data/direction.csv.gz) used the same guard to reverse a
   transferred block (`lifo`) or each group of eight (`octet`) on an empty
   recipient. At four owners, median polls for the full run fell from
   81,579.5 to 68,275 with `lifo`. Reversing the application's join
   traversal reduced the incremental CPU benefit from 15.2% to 1.0%.
4. [Waiter](data/waiter.csv.gz) left the first transferred child at the
   front and reversed the rest (`head`), or kept all children in order and
   sent the producer's first matching wake to the FIFO (`parent`). The
   latter reduced median polls from 81,638.5 to 66,267 at four owners,
   but it can delay a wake unrelated to a join. A task ID cannot establish
   which resource woke a waiting task.
5. [Size](data/size.csv.gz) gave the earliest helper another 32 children
   and permitted a smaller local reserve on repeated wide groups (`weight`).
   The estimate also used the final observed width. At width 256 and four
   owners, CPU rose 19.7%, elapsed time 31.6% and p99 44.8%. Combining
   this policy with `head` (`combo`) helped some ordered groups but on
   reversed joins at width 512 and eight owners, elapsed time rose 25.5%
   and p99 rose 82.4%.

These are exploratory series. They used all six arm orders for triples
or a four-row balanced Latin square for four-arm trials. We kept all
5,112 timing rows. Guest-wide steal ticks totaled 1,518 of 547,115 across
the subprocess windows. Each timed region covers the full process on a
warmed runtime. The p99 and p99.9 values include submission and ordered
collection. Ratios with a zero denominator in any pair are left blank.

## Code generation and system calls

The [linked instruction counts](native/) use the exact [executables](executables.sha256)
from the Linux run. File labels map the five original build directories
to the series names. In `Core::offer_chunk` the base had 147 instructions,
`lifo` had 188 and `head` had 197. Each contained one explicit lock prefix
and one memory exchange. `parent` also changed `Lane::push` from 294 to
325 instructions. These are static counts including cold branches.

The [separate syscall replays](syscalls.csv) ran under `strace -f -c`
once per variant and budget. At four owners the base recorded 3,976
futex calls, `lifo` 1,486 and `bounded` 4,781. At eight the counts were
4,331, 3,457 and 4,031. Tracing can change queue drain and parking
behavior. These counts cover the process lifetime, including startup.

## Reproduce

Run the offline checks from this directory. They read the compressed
data and verify the complete order, flags, work, times, accounting and
summary. The tests also reject mismatched binaries and malformed spans.

```sh
python3 -B study.py --check
python3 -B waves.py
python3 -B syscall_replay.py
python3 -B -m unittest
```

On Linux with `taskset`, `patch`, `shasum`, GNU objdump and the pinned
base commit available locally, run `bash build.sh direction run` for
one complete comparison. Substitute `position`, `limit`, `waiter`, `size`,
`stock` or `wakes` to repeat another. Use `stage` in place of `run` to
apply the patches and check the source hashes only. Each invocation
requires a fresh `target/order-SERIES`. Run `python3 -B syscall_replay.py
base=../../../target/order-direction/base/target/release/examples/compare
lifo=../../../target/order-direction/lifo/target/release/examples/compare`
for a separate two-arm trace. The original captures used separate build
directories. The consolidated replay applies the same [variant patches](variants/)
and generates the same diagnostic sources.
