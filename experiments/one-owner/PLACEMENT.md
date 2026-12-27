# Does one owner need an atomic placement ticket?

**Keep the existing submission path.** Two shortcuts reduced the cost of
posting to a worker that could not consume the queue. With that worker
running, 32-job requests used more CPU and took longer to finish. The
more useful change was to [avoid unnecessary wakeups](README.md) when
the caller itself can execute the jobs.

## The two changes

At [75b9eb5](https://github.com/pwrdrvr/unslow/tree/75b9eb50f691c14e3b0e651ffc093d03fe2234c2),
a pool with one owner can still advance its round-robin counter when
an external task arrives. The chosen index must be zero. Both variants
keep the inbox, accepting and stopping checks, sleeping worker signal,
task and join state unchanged. They also check that 288 submissions
using the handle, entered context and `block_on` leave the ticket
untouched and complete correctly with either one or four physical workers.

* [sole](sole.patch.gz) returns early and duplicates the call to insert.
* [single](single.patch.gz) selects a lane by reference and shares the
  call to insert with the multi-owner path.

The [old](old-requests.csv), [sole](sole-requests.csv) and
[single](single-requests.csv) linked x86-64 reports show why a local
instruction count is inadequate. In `requests::owner::run::{closure#0}`,
the original had 866 instructions with nine explicit lock prefixes and
seven implicit memory exchanges. `sole` had 713 with five and three.
Its separately emitted `Lane::inject_ready` had another 256 with three
and four. `single` had 862 with eight and seven in the caller. Distinct
code paths share these sites. The counts neither determine the executed
cost nor isolate reference counting.

## Stop the consumer, then let it run

In the [posting client](post.rs), a worker signals that it is occupied
and waits for release. On the same CPU, the application publishes 8,192
indexed tasks while the worker poll count stays unchanged. Timing ends
before release. Every task is then joined and checked. Each process
executes two warmups and 16 measured rounds.

The first [192 processes](post.csv) rotated the arms unevenly within
each submission mode. The [second 192](balanced.csv.gz) put every arm
in each position four times per mode. Both used the same three binaries.
`repeat` is another invocation of the original. Values are median CPU
changes across the 16 matched blocks per mode. Negative is cheaper.

| Scope of submission | First sole | First single | Balanced sole | Balanced single | Balanced repeat |
| --- | ---: | ---: | ---: | ---: | ---: |
| Outside any runtime context | −13.1% | −9.8% | −9.8% | −7.9% | +4.3% |
| A synchronous `enter` guard | −15.8% | −12.3% | −13.5% | −11.8% | −0.5% |
| Inside a `block_on` poll | −11.5% | −9.1% | −13.9% | −11.9% | −4.6% |

The [request client](../admission/requests.rs) allows the worker to run
and includes joining the tasks. Each task executes 24 arithmetic rounds
in the example below. Each process issues 1,024 waves of 32 from inside
`block_on`, with one scheduler worker and one allowed CPU. Each cell
compares 12 pairs of fresh processes.

| Change | CPU per job | Elapsed | p99 | Voluntary switches | Worker parks |
| --- | ---: | ---: | ---: | ---: | ---: |
| [First run](requests-pairs.csv), sole | +8.5% | +8.4% | +9.1% | +24.4% | −6.3% |
| [Repeat](paired-requests-pairs.csv), sole | +10.3% | +10.3% | +3.5% | +21.7% | −7.4% |
| Repeat, single | +12.5% | +12.5% | +10.2% | +24.7% | −8.2% |

`single` lost on CPU, elapsed and p99 in every one of the 12 pairs.
Fewer recorded parks did not imply fewer process switches. The sign
also depends on width. At 10,000 jobs in a wave, the second run found
11.4% lower median paired CPU for `single`, with only 8 of 12 pairs
cheaper. All widths, including the zero-round check, remain in the
[initial](requests.csv.gz) and [repeat](paired-requests.csv.gz) records.
Neither shortcut is in the runtime.

The clean rebuild preserved the reversal. Inside `block_on`,
[posting alone](rebuild/balanced-pairs.csv) saved 15.1% CPU with `sole`
and 8.5% with `single`. In the [32-job request](rebuild/requests-pairs.csv)
`sole` cost 7.3% more CPU. In the [second comparison](rebuild/paired-requests-pairs.csv)
`sole` cost 8.2% more and `single` cost 10.6% more. With `single`
p99 rose 15.7%.

## When a caller can do the work itself

The [setup generator](modes.py) checks the hash of the original request
client, replaces part of `main` and checks the byte identity of everything
before `main`. Each runtime enables its drivers. The [1,152 launches](modes.csv.gz)
use the same executable and the original placement implementation.
`workers=1` is the argument to this client. Both current-thread builders
start zero Unslow worker threads. The reserve configuration starts four.
Here are process medians at 32 jobs per wave submitted inside `block_on`,
one allowed CPU and 12 blocks.

| Runtime | CPU ns/job | M jobs/s | p99 µs | p99.9 µs | Voluntary switches |
| --- | ---: | ---: | ---: | ---: | ---: |
| Tokio, one pool worker | 3,055 | 0.33 | 117.48 | 134.37 | 29,679 |
| Unslow, one pool worker | 650 | 1.54 | 59.16 | 80.98 | 5,059 |
| Unslow, four workers with one owner | 686 | 1.46 | 61.91 | 82.25 | 5,783 |
| Unslow, native caller with separate driver, before the fix | 535 | 1.87 | 16.16 | 31.06 | 1 |
| Unslow, default caller | 353 | 2.83 | 15.34 | 34.21 | 0 |
| Tokio, current thread | 280 | 3.57 | 10.85 | 25.82 | 0 |

This is a choice of execution topology. With 10,000 jobs per wave and
the same CPU mask the result between the two main Unslow setups flipped.
The single pool worker used 330 ns/job and reached 2.27 ms p99. The
default caller used 366 ns/job and reached 2.54 ms p99.
[Separate traces](calls.csv) exposed the 38,024 futex calls on the
native caller that led to the [wake change](README.md).

Use a caller-driven runtime only when a caller of `Runtime::block_on`
will be present while spawned tasks need progress. One blocking poll
can stop all the tasks. A separate I/O driver can keep polling stock
Tokio operations, but it cannot execute an Unslow sibling. The
[execution guide](../../docs/runtime.md#caller-driven-runtimes) gives
the ownership and timer rules.
