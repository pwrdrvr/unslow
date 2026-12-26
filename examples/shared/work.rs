// Deliberately compiled twice. Only the tokio import differs.
use super::{Case, Job, Settings, compute, thread_id};
use std::time::Instant;

async fn chain(i: usize, rounds: usize) -> (u64, u64, u64) {
    let parent = thread_id();
    let child = tokio::spawn(async move {
        let child = thread_id();
        let (leaf, value) = tokio::spawn(async move {
            (thread_id(), compute(i, rounds))
        }).await.unwrap();
        let edges = u64::from(child != parent) + u64::from(leaf != child);
        (value, edges, u64::from(thread_id() != child))
    }).await.unwrap();
    (child.0, child.1, child.2 + u64::from(thread_id() != parent))
}

async fn client(id: usize, s: Settings) -> Vec<Job> {
    let mut results = Vec::with_capacity(s.jobs.div_ceil(s.clients));
    let mut sequence = (id..s.jobs).step_by(s.clients);
    match s.case {
        Case::Chain | Case::Yield => {
            for i in sequence {
                let start = Instant::now();
                let (value, edges, resumes) = if s.case == Case::Chain {
                    chain(i, s.rounds).await
                } else {
                    let from = thread_id();
                    tokio::task::yield_now().await;
                    (compute(i, s.rounds), 0, u64::from(thread_id() != from))
                };
                results.push(Job::new(start, value, edges, resumes));
            }
        }
        Case::Fanout | Case::Inject => {
            let mut children = Vec::with_capacity(s.width);
            loop {
                let from = thread_id();
                for i in (&mut sequence).take(s.width) {
                    let start = Instant::now();
                    let join = tokio::spawn(async move {
                        (compute(i, s.rounds), thread_id())
                    });
                    children.push((start, join));
                }
                if children.is_empty() { break; }
                let mut previous = from;
                for (start, child) in children.drain(..) {
                    let (value, on) = child.await.unwrap();
                    let resumed = thread_id();
                    results.push(Job::new(start, value, u64::from(from != on), u64::from(previous != resumed)));
                    previous = resumed;
                }
            }
        }
        #[cfg(feature = "tokio")]
        Case::Echo => {
            use tokio::io::{AsyncReadExt, AsyncWriteExt};
            use tokio::net::{TcpListener, TcpStream};
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let address = listener.local_addr().unwrap();
            let count = sequence.len();
            let server = tokio::spawn(async move {
                let (mut socket, _) = listener.accept().await.unwrap();
                socket.set_nodelay(true).unwrap();
                for _ in 0..count {
                    let i = socket.read_u64().await.unwrap();
                    socket.write_u64(compute(i as usize, s.rounds)).await.unwrap();
                }
            });
            let mut stream = TcpStream::connect(address).await.unwrap();
            stream.set_nodelay(true).unwrap();
            for i in sequence {
                let start = Instant::now();
                let from = thread_id();
                stream.write_u64(i as u64).await.unwrap();
                let value = stream.read_u64().await.unwrap();
                results.push(Job::new(start, value, 0, u64::from(thread_id() != from)));
            }
            server.await.unwrap();
        }
    }
    results
}

pub async fn run(s: Settings) -> Vec<Vec<Job>> {
    if s.case == Case::Inject {
        return vec![client(0, s).await];
    }
    let clients: Vec<_> = (0..s.clients).map(|id| tokio::spawn(client(id, s))).collect();
    let mut jobs = Vec::with_capacity(clients.len());
    for join in clients {
        jobs.push(join.await.unwrap());
    }
    jobs
}
