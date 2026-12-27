# Recovering locality after a rescue

The [decision and final controls](RECOVERY.md) describe the measured
reciprocal reply rule now in the runtime. The earlier trials below
explain why a counter of wakes alone was insufficient.

One stalled parent can need another worker to poll a child. If the two
later exchange messages for the rest of their lives, that rescue can turn
every local round trip into two cross-thread wakeups. A counter on just the
requester can report zero changes while the two endpoints remain apart.

These are **controlled experiments on [d5813d4](https://github.com/pwrdrvr/unslow/tree/d5813d4e1e66a487f7137e9ae08d83028ce4e878)**.
They compare two possible changes to Unslow against that revision. The
tests deliberately force a split. Use a separate unchanged application
to measure how often that situation occurs in practice.

The [follow-up](REPLIES.md) does that and tests an unrelated timer.
The timer defeats the park rule. Checking who woke the task and how
long it waited worked better in the follow-up.

## Eight pairs and one late finisher

Each pair makes 200,000 sequential requests with one in flight. The
requester and responder are Unslow tasks connected by bounded channels.
Only the last requester blocks at startup waiting for its child. This
forces the watchdog to rescue that child before measurement. Once all
pairs are staged, the clock starts, the gates open and the program checks
1,600,000 round trips. There are 12 owners and 12 workers on eight vCPUs.

| Rule | Last pair to finish, ms | Next to last, ms | CPU ns/reply | User ms | System ms | Voluntary switches | Split pair p99 µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Existing placement | 2,974 | 99 | 2,478 | 1,673 | 2,250 | 408,005 | 30.15 |
| Repeated polls | 104 | 101 | 454 | 719 | 10 | 377 | 0.76 |
| Repeated sleeps | 108 | 100 | 440 | 693 | 10 | 386 | 0.59 |

These are separate medians over six launches. The slowest and second
slowest pairs are selected within each launch. The existing placement
kept the last requester's peer remote for all 200,000 replies in all six
runs. With the sleep rule the median dropped to eight remote replies
and one placement back at home. The same comparison with one forced
pair and 65,536 requests took 910 ms and 42 ms respectively.

For the eight-pair control with no forced split, three of six baseline
processes took 2.43–2.67 s and each recorded more than 160,000 remote
replies on at least one pair. The other three took 79–115 ms. All six
sleep-rule processes took 102–129 ms. A median alone hides this mixture.

## Why the count matters

Both variants only consider a dormant task awakened from its original
owner after it has moved. A cheap identity check excludes foreign runtimes,
replacement helpers and superseded drivers. They attempt to lock only the
sender's own queue, reject backlog and check the transfer cooldown before
placing the task there. Failure follows the original wake path. No search
or periodic probe is introduced.

- [Repeated polls](rejoin.patch), called `rejoin` in the data, looks for
  the same pair across eight different driver turns.
- [Repeated sleeps](parks.patch), called `parks`, requires eight changes of
  the sender's park counter between such wakes. It counts attempted waits
  on the worker condition variable. A wake can be spurious, and the wait
  can have another cause. This is an estimate of lost locality.

**Reject the poll rule.** In the `mixed` control the requester blocks
synchronously on each reply, then yields once. It needs a second worker
on every exchange. Counting driver turns moved the peer behind the blocked
requester 41–52 times per run. Each misplaced wake required another rescue.

| Rule | 2,048 replies, ms | Reply p99 µs | Placements back at home | Additional rescues |
| --- | ---: | ---: | ---: | ---: |
| Existing placement | 46.6 | 50 | 0 | 0 |
| Repeated polls | 84.4 | 897 | 43.5 | 43.5 |
| Repeated sleeps | 43.7 | 48 | 0 | 0 |

In `sync`, the same exchanges run inside one synchronous poll. Neither
variant moved the peer back, and the sleep variant's median CPU rose
from 20.30 to 21.13 µs per reply. A park between synchronous requests
for an unrelated reason could still fool the sleep rule. Keep that
question open before adopting a general policy.

## Evidence and controls

[Individual pairs](results/data.csv) · [medians](results/medians.csv) ·
[program digests](results/programs.sha256) ·
[workload](peers.rs) · [progress checks](peer_progress.rs)

- The 396 rows describe 144 fresh processes. Within a process the
  accounting fields repeat for each pair. CPU per reply divides total
  process user plus system time by the count across **all** pairs.
  Three whole-process windows recorded positive guest steal ticks.
- Both endpoint IDs are recorded at the first assignment and after the
  last reply, with change counts and the number of cross-worker replies.
  With no reserves a worker index also identifies an owner. `home` counts
  placements on a wake. A subsequent rescue can prevent any local reply.
  `moves` and `stalls` count dequeues away from the queue placement and
  exclude these direct wake placements. `setup_stall` is outside the clock.
- Each side checks the sequence and every reply. The requester also
  checks the aggregate checksum and joins the responder. A single
  responder poll can process multiple messages. No lower poll bound
  per reply is assumed.
- Logs from [base](results/base.txt), [poll](results/rejoin.txt) and
  [sleep](results/parks.txt) show a successful rescue after the sender
  starts blocking again, a non-returning poll, and same-numbered workers
  in different runtimes. Both candidate runs actually reunited the peer
  before the forced second blockage.
- An initial shared Cargo directory returned stale code. A later driver
  copied stale binaries and stopped on an incorrect one-poll-per-message
  assumption. Neither attempt contributes any rows. For the complete
  restart each arm had its own build directory. We checked the digests of
  all executables for duplicates before starting the 144 processes.

## Reproduction

Linux x86-64 on an eight-vCPU AMD EPYC guest, Rust 1.97.1 and Tokio
1.55.0. Run from the repository root. The setup exports the pinned
revision, applies each candidate independently, and changes one counter
read in the common program. It checks all features and runs the release
progress tests. Each scenario sees all six permutations of the three
executables. Choose a new target directory for a new study.

```sh
d=experiments/peers
bash "$d/build.sh" target/peers
python3 -B "$d/pairs.py" target/peers/data.csv target/peers/bin > target/peers/medians.csv
```

For an offline replay with Python 3.11 or newer, run

```sh
python3 -B -m unittest discover -s experiments/peers
python3 -B experiments/peers/pairs.py experiments/peers/results/data.csv | diff -u experiments/peers/results/medians.csv -
```
