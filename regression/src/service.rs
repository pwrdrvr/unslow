// Adapted from benches/examples/scheduler_service.rs. See SOURCES.md and licenses/.
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::mpsc;

const GET: &[u8] = b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n";
const OK: &[u8] = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok";

#[cfg(unix)]
fn cpu_ns() -> u64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: ts is writable for the duration of the call.
    assert_eq!(
        unsafe { libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut ts) },
        0
    );
    ts.tv_sec as u64 * 1_000_000_000 + ts.tv_nsec as u64
}

#[cfg(unix)]
fn usage() -> [i64; 4] {
    let mut stats = std::mem::MaybeUninit::uninit();
    // SAFETY: getrusage initializes the entire struct on success.
    let r = unsafe {
        assert_eq!(libc::getrusage(libc::RUSAGE_SELF, stats.as_mut_ptr()), 0);
        stats.assume_init()
    };
    let us = |t: libc::timeval| t.tv_sec as i64 * 1_000_000 + t.tv_usec as i64;
    [
        us(r.ru_utime),
        us(r.ru_stime),
        r.ru_nvcsw as i64,
        r.ru_nivcsw as i64,
    ]
}

fn workload(case: &str, lane: usize) -> &str {
    if case == "mixed" {
        ["ping", "echo", "relay", "downstream", "fork"][lane % 5]
    } else {
        case
    }
}

// One verified fixed-size response per connection type. The echo
// copies the actual request body. CPU results are verified on the client.
fn frames(kind: &str, lane: usize) -> (Vec<u8>, Vec<u8>) {
    if kind == "echo" {
        let mut req =
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 65536\r\n\r\n".to_vec();
        let mut resp = b"HTTP/1.1 200 OK\r\nContent-Length: 65536\r\n\r\n".to_vec();
        req.extend((0..65536).map(|i| (lane + i) as u8));
        resp.extend_from_slice(&req[req.len() - 65536..]);
        (req, resp)
    } else if matches!(
        kind,
        "fork" | "pipeline" | "relay" | "fanin" | "skew" | "first" | "sliced"
    ) {
        let mut resp = b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\n".to_vec();
        resp.extend_from_slice(&[0; 8]);
        (GET.to_vec(), resp)
    } else {
        (GET.to_vec(), OK.to_vec())
    }
}

fn compute(seed: u64, steps: usize) -> u64 {
    let mut v = std::hint::black_box(seed);
    for _ in 0..steps {
        v = v.wrapping_mul(6364136223846793005).rotate_left(13);
    }
    v
}

fn fanout(kind: &str) -> u64 {
    if kind == "fork" { 8 } else { 64 }
}

// A small future that can advance a bounded amount on each poll.
// The client verifies the result with a single uninterrupted computation.
async fn sliced(mut value: u64) -> u64 {
    let mut remaining = 8;
    std::future::poll_fn(|cx| {
        if remaining == 0 {
            return std::task::Poll::Ready(value);
        }
        value = compute(value, 16);
        remaining -= 1;
        cx.waker().wake_by_ref();
        std::task::Poll::Pending
    })
    .await
}

fn child_work(kind: &str, i: u64) -> usize {
    match kind {
        "skew" if i == 0 => 64 * 4096,
        _ => 4096,
    }
}

async fn exchange(stream: &mut TcpStream, req: &[u8], expected: &[u8], buf: &mut [u8]) {
    stream.write_all(req).await.unwrap();
    stream.read_exact(buf).await.unwrap();
    assert_eq!(buf, expected);
}

// A bounded run can finish a lane early when arrivals were shed.
// Treat EOF as normal only between complete request frames.
async fn next_request(s: &mut TcpStream, buf: &mut [u8], bounded: bool) -> bool {
    if bounded {
        let n = s.read(buf).await.unwrap();
        if n == 0 {
            return false;
        }
        s.read_exact(&mut buf[n..]).await.unwrap();
    } else {
        s.read_exact(buf).await.unwrap();
    }
    true
}

async fn serve(
    mut socket: TcpStream,
    kind: String,
    lane: usize,
    downstream: u16,
    count: usize,
    bounded: bool,
) {
    socket.set_nodelay(true).unwrap();
    let (req, mut resp) = frames(&kind, lane);
    let mut buf = vec![0; req.len()];
    let mut peer = if matches!(kind.as_str(), "downstream" | "pipeline") {
        let s = TcpStream::connect(("127.0.0.1", downstream)).await.unwrap();
        s.set_nodelay(true).unwrap();
        Some(s)
    } else {
        None
    };
    let relay = if kind == "relay" {
        let (tx, mut rx) = mpsc::channel::<u64>(1);
        let (back, replies) = mpsc::channel(1);
        drop(tokio::spawn(async move {
            while let Some(value) = rx.recv().await {
                back.send(value + 1).await.unwrap();
            }
        }));
        Some((tx, replies))
    } else {
        None
    };
    let mut relay = relay;
    for _ in 0..count {
        if !next_request(&mut socket, &mut buf, bounded).await {
            break;
        }
        let len = resp.len();
        if kind == "echo" {
            assert_eq!(buf[..buf.len() - 65536], req[..req.len() - 65536]);
            resp[len - 65536..].copy_from_slice(&buf[buf.len() - 65536..]);
        } else {
            assert_eq!(buf, req);
        }
        if let Some(peer) = &mut peer {
            exchange(peer, GET, OK, &mut [0; OK.len()]).await;
        }
        let seed = lane as u64 + 1;
        let result = match kind.as_str() {
            "relay" => {
                let (tx, rx) = relay.as_mut().unwrap();
                let mut n = seed;
                for _ in 0..64 {
                    tx.send(n).await.unwrap();
                    n = rx.recv().await.unwrap();
                }
                Some(n)
            }
            "first" => {
                // All replicas return the same verified result. Give
                // one a short path, then abort and drain the losers.
                let mut tasks = tokio::task::JoinSet::new();
                for i in 0..64 {
                    tasks.spawn(async move {
                        if i != 0 {
                            std::hint::black_box(compute(seed + i, 4096));
                        }
                        compute(seed, 8)
                    });
                }
                let result = tasks.join_next().await.unwrap().unwrap();
                tasks.abort_all();
                while let Some(done) = tasks.join_next().await {
                    if let Err(e) = done {
                        assert!(e.is_cancelled());
                    }
                }
                Some(result)
            }
            "fork" | "fanin" | "skew" | "sliced" => {
                let mut tasks = tokio::task::JoinSet::new();
                for i in 0..fanout(&kind) {
                    if kind == "sliced" {
                        tasks.spawn(sliced(seed + i));
                    } else {
                        let steps = child_work(&kind, i);
                        tasks.spawn(async move { compute(seed + i, steps) });
                    }
                }
                let mut value = 0;
                while let Some(v) = tasks.join_next().await {
                    value ^= v.unwrap();
                }
                Some(value)
            }
            "pipeline" => Some(
                tokio::task::spawn_blocking(move || compute(seed, 8_000_000))
                    .await
                    .unwrap(),
            ),
            "ping" | "echo" | "downstream" => None,
            _ => unreachable!(),
        };
        if let Some(value) = result {
            resp[len - 8..].copy_from_slice(&value.to_be_bytes());
        }
        socket.write_all(&resp).await.unwrap();
    }
}

async fn server(case: &str, lanes: usize, per_lane: usize, downstream: u16) {
    let bounded = case.starts_with("bounded-");
    let case = case.strip_prefix("bounded-").unwrap_or(case);
    let listen = TcpListener::bind("127.0.0.1:0").await.unwrap();
    println!("{}", listen.local_addr().unwrap().port());
    let mut tasks = tokio::task::JoinSet::new();
    for lane in 0..lanes {
        let (s, _) = listen.accept().await.unwrap();
        tasks.spawn(serve(
            s,
            workload(case, lane).to_string(),
            lane,
            downstream,
            per_lane + 1,
            bounded,
        ));
    }
    // Client has verified one warm-up exchange per connection.
    let mut line = String::new();
    std::io::stdin().read_line(&mut line).unwrap();
    assert_eq!(line, "start\n");
    let before = std::env::var_os("PROBE_SERVICE_STATS").map(|_| usage());
    let start = cpu_ns();
    println!("ready");
    while let Some(done) = tasks.join_next().await {
        done.unwrap();
    }
    let elapsed = cpu_ns() - start;
    if let Some(before) = before {
        let after = usage();
        let mut delta = after;
        for (value, start) in delta.iter_mut().zip(before) {
            *value -= start;
        }
        #[cfg(windows)]
        eprintln!("cpu_clock \"GetProcessTimes\"");
        eprintln!("usage {delta:?}");
    }
    println!("{elapsed}");
}

struct Server(Child);
impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn arrival_ns(index: u64, rate: u64, pulse: bool) -> u64 {
    if pulse {
        assert_eq!(rate, 4000);
        index / 32 * 8_000_000 + index % 32 * 125_000
    } else {
        index * 1_000_000_000 / rate
    }
}

#[test]
fn fixed_rate_spacing() {
    assert_eq!(arrival_ns(32, 4000, false), 8_000_000);
    assert_eq!(arrival_ns(31, 4000, true), 3_875_000);
    assert_eq!(arrival_ns(32, 4000, true), 8_000_000);
    assert_eq!(arrival_ns(63, 4000, true), 11_875_000);
    for i in 1..64 {
        assert!(arrival_ns(i, 4000, true) > arrival_ns(i - 1, 4000, true));
    }
}

async fn client(
    binary: &str,
    args: &[String],
    case: &str,
    lanes: usize,
    per_lane: usize,
    rate: u64,
) {
    let bounded = case.starts_with("bounded-");
    let case = case.strip_prefix("bounded-").unwrap_or(case);
    let downstream = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = downstream.local_addr().unwrap().port();
    drop(tokio::spawn(async move {
        loop {
            let (mut s, _) = downstream.accept().await.unwrap();
            s.set_nodelay(true).unwrap();
            drop(tokio::spawn(async move {
                let mut request = [0; GET.len()];
                for _ in 0..=per_lane {
                    if !next_request(&mut s, &mut request, bounded).await {
                        break;
                    }
                    assert_eq!(request, GET);
                    tokio::time::sleep(Duration::from_millis(10)).await;
                    s.write_all(OK).await.unwrap();
                }
            }));
        }
    }));
    let mut child = Server(
        Command::new(binary)
            .arg("server")
            .args(args)
            .arg(port.to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let mut lines = BufReader::new(child.0.stdout.take().unwrap())
        .lines()
        .map(Result::unwrap);
    let port: u16 = lines.next().unwrap().parse().unwrap();
    let mut senders = Vec::new();
    let mut tasks = tokio::task::JoinSet::new();
    for lane in 0..lanes {
        let mut s = TcpStream::connect(("127.0.0.1", port)).await.unwrap();
        s.set_nodelay(true).unwrap();
        let kind = workload(case, lane);
        let (req, mut resp) = frames(kind, lane);
        let seed = lane as u64 + 1;
        let value = match kind {
            "relay" => Some(seed + 64),
            "sliced" => Some((0..64).fold(0, |v, i| v ^ compute(seed + i, 8 * 16))),
            "first" => Some(compute(seed, 8)),
            "fork" | "fanin" | "skew" => {
                Some((0..fanout(kind)).fold(0, |v, i| v ^ compute(seed + i, child_work(kind, i))))
            }
            "pipeline" => Some(compute(seed, 8_000_000)),
            _ => None,
        };
        let len = resp.len();
        if let Some(v) = value {
            resp[len - 8..].copy_from_slice(&v.to_be_bytes());
        }
        let mut buf = vec![0; len];
        exchange(&mut s, &req, &resp, &mut buf).await;
        let (tx, mut rx) = mpsc::unbounded_channel::<Instant>();
        senders.push(tx);
        tasks.spawn(async move {
            let mut samples = Vec::with_capacity(per_lane);
            let mut available = None;
            let mut dropped = 0;
            while let Some(due) = rx.recv().await {
                // Admission uses the intended arrival time. A slow producer
                // must not turn requests that overlapped into successes.
                if bounded && available.is_some_and(|end| due < end) {
                    dropped += 1;
                    continue;
                }
                let late = due.elapsed();
                exchange(&mut s, &req, &resp, &mut buf).await;
                let end = Instant::now();
                available = Some(end);
                samples.push((due, (end - due).as_nanos(), late.as_nanos()));
            }
            assert_eq!(samples.len() + dropped, per_lane);
            (samples, dropped)
        });
    }
    child.0.stdin.take().unwrap().write_all(b"start\n").unwrap();
    assert_eq!(lines.next().unwrap(), "ready");
    let count = lanes * per_lane;
    let pulse = std::env::var_os("PROBE_PULSE").is_some();
    let spin = std::env::var_os("PROBE_SPIN_DRIVER").is_some();
    assert!(!pulse || (rate == 4000 && count % 32 == 0));
    let trace = std::env::var_os("PROBE_ARRIVALS");
    let mut events = Vec::with_capacity(if trace.is_some() { count } else { 0 });
    if let Ok(offset) = std::env::var("PROBE_LANE_OFFSET") {
        senders.rotate_left(offset.parse::<usize>().unwrap() % lanes);
    }
    let driver_start = cpu_ns();
    let start = Instant::now();
    // The block_on caller is external. Keep releasing arrivals even
    // when a connection is busy and include all queueing in latency.
    for i in 0..count {
        let due = start + Duration::from_nanos(arrival_ns(i as u64, rate, pulse));
        if spin {
            // The external feeder keeps one logical CPU busy. Charge it
            // to the client and use the same mode for both schedules.
            while Instant::now() < due {
                std::hint::spin_loop();
            }
        } else {
            std::thread::sleep(due.saturating_duration_since(Instant::now()));
        }
        senders[i % lanes].send(due).unwrap();
    }
    drop(senders);
    let mut latency = Vec::with_capacity(count);
    let mut lateness = Vec::with_capacity(count);
    let mut dropped = 0;
    while let Some(done) = tasks.join_next().await {
        let (samples, skipped) = done.unwrap();
        dropped += skipped;
        for (due, elapsed, late) in samples {
            if trace.is_some() {
                events.push(((due - start).as_nanos(), late, elapsed));
            }
            latency.push(elapsed);
            lateness.push(late);
        }
    }
    let elapsed = start.elapsed().as_nanos();
    let driver_cpu = cpu_ns() - driver_start;
    let cpu: u64 = lines.next().unwrap().parse().unwrap();
    assert!(child.0.wait().unwrap().success());
    // Serialize only after both process clocks stop. Missing scheduled
    // timestamps are pre-dispatch skips in bounded admission mode.
    if let Some(path) = trace {
        let file = std::fs::File::create_new(path).unwrap();
        let mut out = std::io::BufWriter::new(file);
        for (due, lag, total) in events {
            writeln!(out, "{due},{lag},{total}").unwrap();
        }
        out.flush().unwrap();
    }
    if bounded {
        assert!(!latency.is_empty());
        assert_eq!(latency.len() + dropped, count);
        eprintln!("dropped {dropped}");
    } else {
        assert_eq!(latency.len(), count);
    }
    let count = latency.len();
    latency.sort_unstable();
    lateness.sort_unstable();
    let i99 = (count * 99).div_ceil(100) - 1;
    if std::env::var_os("PROBE_SERVICE_STATS").is_some() {
        eprintln!("p999 {}", latency[(count * 999).div_ceil(1000) - 1]);
        eprintln!("p95 {}", latency[(count * 95).div_ceil(100) - 1]);
        eprintln!("driver_cpu {driver_cpu}");
        eprintln!("pulse {pulse}");
        eprintln!("spin {spin}");
    }
    println!(
        r#"{{"count":{},"cpu_ns":{},"elapsed_ns":{},"p50_ns":{},"p99_ns":{},"start_late_p99_ns":{},"max_ns":{}}}"#,
        count,
        cpu,
        elapsed,
        latency[(count - 1) / 2],
        latency[i99],
        lateness[i99],
        latency[count - 1]
    );
}

pub(super) fn run(rt: tokio::runtime::Runtime, args: &[String]) {
    let case = &args[1];
    let lanes = args[3].parse().unwrap();
    let per_lane = args[4].parse().unwrap();
    let rate = args[5].parse().unwrap();
    if args[0] == "server" {
        rt.block_on(server(case, lanes, per_lane, args[6].parse().unwrap()));
    } else {
        rt.block_on(client(&args[0], &args[1..], case, lanes, per_lane, rate));
    }
}
