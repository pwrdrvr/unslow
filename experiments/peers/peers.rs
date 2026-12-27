//! Force a real stall transfer before timing a conversation. At U1 each
//! endpoint's physical worker number is also its current owner number.
#[path = "shared/usage.rs"]
mod usage;
use std::sync::mpsc;
use std::time::{Duration, Instant};
use unslow::{Builder, spawn, worker_id, yield_now};

const LIMIT: Duration = Duration::from_secs(4);

struct Lane {
    id: usize,
    sender: [usize; 2],
    peer: [usize; 2],
    changes: [usize; 2],
    cross: usize,
    checksum: u64,
    first_local: Option<u64>,
    times: Vec<u64>,
    finished: u64,
}

async fn actor(
    id: usize,
    n: u64,
    split: bool,
    synchronous: bool,
    yielding: bool,
    staged: mpsc::Sender<()>,
    gate: mpsc::Receiver<Instant>,
) -> Lane {
    let origin = worker_id().unwrap();
    let (started, initial) = mpsc::channel();
    let (ready, first) = tokio::sync::oneshot::channel();
    let (send, mut requests) = tokio::sync::mpsc::channel::<u64>(1);
    let (sync_tx, sync_rx) = mpsc::channel();
    let (tx, mut rx) = tokio::sync::mpsc::channel(1);
    let responder = spawn(async move {
        let original = worker_id().unwrap();
        if split {
            started.send(original).unwrap()
        } else {
            ready.send(original).unwrap()
        };
        for expected in 0..n {
            let value = requests.recv().await.unwrap();
            assert_eq!(value, expected);
            let reply = (value.wrapping_mul(19).wrapping_add(7), worker_id().unwrap());
            if synchronous {
                sync_tx.send(reply).unwrap();
            } else {
                tx.send(reply).await.unwrap();
            }
        }
    });
    let initial_peer = if split {
        initial.recv_timeout(LIMIT).unwrap()
    } else {
        first.await.unwrap()
    };
    assert_eq!(initial_peer != origin, split);
    assert_eq!(worker_id(), Some(origin));
    let mut result = Lane {
        id,
        sender: [origin; 2],
        peer: [initial_peer; 2],
        changes: [0; 2],
        cross: 0,
        checksum: 0,
        first_local: None,
        times: Vec::with_capacity(n as usize),
        finished: 0,
    };
    staged.send(()).unwrap();
    let start = gate.recv_timeout(LIMIT).unwrap();
    for i in 0..n {
        let sent = Instant::now();
        let (value, peer) = if synchronous {
            send.try_send(i).unwrap();
            sync_rx.recv_timeout(LIMIT).unwrap()
        } else {
            send.send(i).await.unwrap();
            rx.recv().await.unwrap()
        };
        result.times.push(sent.elapsed().as_nanos() as u64);
        assert_eq!(value, i.wrapping_mul(19).wrapping_add(7));
        result.checksum = result.checksum.wrapping_add(value);
        let sender = worker_id().unwrap();
        if peer == sender {
            result.first_local.get_or_insert(i);
        } else {
            result.cross += 1;
        }
        result.changes[0] += usize::from(sender != result.sender[1]);
        result.changes[1] += usize::from(peer != result.peer[1]);
        result.sender[1] = sender;
        result.peer[1] = peer;
        if yielding {
            yield_now().await;
        }
    }
    drop(send);
    responder.await.unwrap();
    result.finished = start.elapsed().as_nanos() as u64;
    result
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [mode, width, count] = &args[..] else {
        panic!("mode, width and count")
    };
    let n = count.parse::<u64>().unwrap();
    let lanes = width.parse::<usize>().unwrap();
    let workers = match lanes {
        1 => 2,
        8 => 12,
        _ => panic!("use 1 or 8 pairs"),
    };
    let (split, synchronous, yielding) = match mode.as_str() {
        "local" => (false, false, false),
        "split" => (true, false, false),
        "sync" => (true, true, false),
        "mixed" => (true, true, true),
        _ => panic!("unknown mode"),
    };
    assert!(!synchronous || lanes == 1);
    let rt = Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .unwrap();
    let mut starts = Vec::new();
    let mut sessions = Vec::new();
    for id in 0..lanes {
        // Hold already staged requesters on their owners until the final
        // pair's startup has finished. No measured messages are in flight.
        let (staged, check) = mpsc::channel();
        let (open, turn) = mpsc::channel();
        sessions.push(rt.spawn(actor(
            id,
            n,
            split && id + 1 == lanes,
            synchronous,
            yielding,
            staged,
            turn,
        )));
        starts.push(open);
        check.recv_timeout(LIMIT * 2).unwrap();
    }
    let before = rt.metrics();
    assert_eq!((before.owners, before.worker_threads), (workers, workers));
    if split {
        assert!(before.stall_moves > 0);
    }
    let costs = usage::Usage::now();
    let start = Instant::now();
    for gate in starts {
        gate.send(start).unwrap();
    }
    let mut results = Vec::with_capacity(lanes);
    for task in sessions {
        results.push(unslow::block_on(task).unwrap());
    }
    let wall = start.elapsed().as_nanos();
    let costs = usage::Usage::now().since(costs);
    let after = rt.metrics();
    let home = 0_u64; // replaced with the optional counter in candidate builds
    let parks = after.parks - before.parks;
    let polls = after.polls - before.polls;
    let stalls = after.stall_moves - before.stall_moves;
    let rescue = before.stall_moves;
    let moves = after.moves() - before.moves();
    println!(
        "mode,lanes,workers,rounds,wall_ns,user_us,sys_us,vol,invol,parks,polls,setup_stall,stalls,moves,home,lane,checksum,completion_ns,p50_ns,p99_ns,p999_ns,max_ns,cross_replies,first_local,requester_start,requester_end,requester_changes,peer_start,peer_end,peer_changes"
    );
    for mut r in results {
        r.times.sort_unstable();
        let p = |k: usize| r.times[(n as usize * k).div_ceil(1000) - 1];
        let found = r.first_local.map_or_else(String::new, |n| n.to_string());
        assert_eq!(r.checksum, 19 * n * (n - 1) / 2 + 7 * n);
        println!(
            "{mode},{lanes},{workers},{n},{wall},{},{},{},{},{parks},{polls},{rescue},{stalls},{moves},{home},{},{},{},{},{},{},{},{},{found},{},{},{},{},{},{}",
            costs.user_us,
            costs.sys_us,
            costs.voluntary,
            costs.involuntary,
            r.id,
            r.checksum,
            r.finished,
            p(500),
            p(990),
            p(999),
            r.times.last().unwrap(),
            r.cross,
            r.sender[0],
            r.sender[1],
            r.changes[0],
            r.peer[0],
            r.peer[1],
            r.changes[1]
        );
    }
}
