# Which work should stay together?

Use the experiment that matches the caller. The builds and work units
differ across studies. Each study includes its replay command.

| Question | Evidence | Decision to test |
| --- | --- | --- |
| Are all the inputs ready before entering Rayon? | [Four workers on Linux and macOS](ownership/README.md) | Put one outer `install` around the ready loop. End the series before waiting for the next arrival. |
| Does the CPU request need helpers? | [Eight streams and four Rayon workers](ownership/tables.md) | A one-worker home helped short independent iterators. Keep a shared pool for unknown mixes, uneven requests and parallel search. |
| Does the kernel dominate? | [The ten M2 Max patterns](kernel/README.md) | Measure CPU, wall time and tail latency alongside calls and switches. Only two of ten patterns passed every screen. |
| Do more workers buy more completed jobs? | [One, four and eight CPUs](https://github.com/pwrdrvr/unslow/tree/053c2e8/regression/studies/scaling) | Separate extra CPU from unused capacity. Check both one-CPU and same-budget references. |
| Can a spare help the next request? | [Fixed-rate arrival experiment](https://github.com/pwrdrvr/unslow/tree/0ee2ac4/regression/applications/arrivals) | Compare an ordered receiver with one that submits independent requests immediately. |

Tokio and Unslow poll futures. Rayon runs CPU jobs and supports borrowed
parallel work within a join or scope. The [owned request
bridge](../src/cpu.rs) lets either async executor await the result of a
Rayon job. A running poll, a serial dependency and an indivisible CPU job
each limit what another worker can do.
