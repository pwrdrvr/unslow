# An application spawn inside an Axum handler

The application and Axum can mean different things by `tokio::spawn`.
[Axum 0.8.9 starts each HTTP connection through stock Tokio](https://docs.rs/axum/0.8.9/src/axum/serve/mod.rs.html#389).
Changing the crate import in an application leaves that call intact.
The question here is whether application code can submit to its own
executor when the handler runs on a library's task.

From this directory, run the following commands on a quiet host.

```sh
cargo test --locked --test serve -- --test-threads=1
cargo tree --locked -i tokio
```

The [test harness](tests/serve.rs) compiles [one service](tests/shared/service.rs)
twice, importing either stock Tokio or Unslow as `tokio`. Each configuration
serves one actual loopback GET with one and four worker threads. Four
tests cover eight fresh servers. All use the same Axum and Hyper builds.
The regression suite has its own lockfile here to keep these dependencies
out of the executor and the timing matrix.

* The application path calls `tokio::spawn` in the handler.
* The control explicitly passes a handle from the server's runtime and
  starts the same future through `handle.spawn`.
* In both cases the child calls `tokio::spawn` again. The grandchild yields,
  waits for a timer and returns 21. The client must receive status 200 and
  body `42`, and the server must finish graceful shutdown.
* An independent stock spawn identifies the Tokio runtime and, under
  Unslow, its dedicated driver thread. The handler runs there. Both
  application tasks must be on Unslow workers when the alias selects
  Unslow. Their worker numbers need not match. The I/O batching option
  is left at its default.

The mechanism check is separate from performance. It cannot establish
parallelism between handlers. CPU work in a handler before a spawn still
occupies the thread that polls the connection. The companion Tokio
scheduler study at `22f0733c` motivated this control with its Axum SSE
workload. This small test uses an ordinary HTTP response and no timing
score.
