use super::{HOLD, Path, Plan, Reply, Request, STREAMS, Value, marked, usage::Window, work};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};
use tokio::runtime::Runtime;
use tokio::sync::mpsc::unbounded_channel;

async fn handler(request: Request, dequeued: Instant, path: Path) -> Reply {
    let started = Instant::now();
    let id = request.id;
    if id == marked(id / STREAMS) {
        match path {
            Path::Clean | Path::Serial => {}
            Path::Ordered | Path::Independent => thread::sleep(HOLD),
            Path::Isolated => tokio::task::spawn_blocking(|| thread::sleep(HOLD))
                .await
                .unwrap(),
        }
    }
    let answer = work(id);
    Reply {
        request,
        dequeued,
        started,
        finished: Instant::now(),
        answer,
    }
}

pub(super) fn run(rt: &Runtime, plan: Plan) -> (Value, Vec<Reply>) {
    let mut senders = Vec::new();
    let mut clients = Vec::new();
    for _ in 0..STREAMS {
        let (tx, mut rx) = unbounded_channel::<Request>();
        let (entered, ready) = mpsc::channel();
        clients.push(rt.spawn(async move {
            let mut handles = Vec::with_capacity(plan.waves);
            let mut replies = Vec::with_capacity(plan.waves);
            entered.send(()).unwrap();
            while let Some(req) = rx.recv().await {
                let handle = tokio::spawn(handler(req, Instant::now(), plan.path));
                if matches!(plan.path, Path::Ordered | Path::Serial) {
                    replies.push(handle.await.unwrap());
                } else {
                    handles.push(handle);
                }
            }
            for handle in handles {
                replies.push(handle.await.unwrap());
            }
            replies
        }));
        ready.recv_timeout(Duration::from_secs(5)).unwrap();
        senders.push(tx);
    }

    // Release from outside both worker pools. If the caller wakes late,
    // preserve the original due time and submit every overdue request.
    let window = Window::start();
    let epoch = Instant::now();
    for wave in 0..plan.waves {
        let due = epoch + plan.period * wave as u32;
        while let Some(left) = due.checked_duration_since(Instant::now()) {
            thread::sleep(left);
        }
        for offset in 0..STREAMS {
            let stream = (wave + offset) % STREAMS;
            senders[stream]
                .send(Request {
                    id: wave * STREAMS + stream,
                    due,
                    sent: Instant::now(),
                })
                .unwrap();
        }
    }
    drop(senders);
    let streams = rt.block_on(async move {
        let mut streams = Vec::new();
        for client in clients {
            streams.push(client.await.unwrap());
        }
        streams
    });
    let row = window.finish();
    let mut replies: Vec<_> = streams.into_iter().flatten().collect();
    replies.sort_unstable_by_key(|r| r.request.id);
    (row, replies)
}
