//! Independent sleeping callers on the same native current-thread queue.
#[path = "shared/usage.rs"]
mod usage;

use std::future::poll_fn;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc;
use std::task::Poll;
use std::thread;
use std::time::{Duration, Instant};
use usage::Usage;

const JOBS: usize = 8192;
const LIMIT: Duration = Duration::from_secs(10);

fn main() {
    let n: usize = std::env::args().nth(1).unwrap().parse().unwrap();
    assert!(n <= 8);
    let mut b = unslow::Builder::new_current_thread();
    #[cfg(feature = "rt")]
    b.separate_driver(true).enable_all();
    let rt = &b.build().unwrap();
    let (tx, rx) = mpsc::channel();
    let released = &AtomicBool::new(false);
    let polls = &AtomicUsize::new(0);
    thread::scope(|scope| {
        rt.block_on(async {
            let begin = rt.metrics().parks;
            for _ in 0..n {
                let tx = tx.clone();
                scope.spawn(move || {
                    let mut first = true;
                    rt.block_on(poll_fn(|cx| {
                        polls.fetch_add(1, Ordering::Relaxed);
                        if std::mem::take(&mut first) {
                            tx.send(cx.waker().clone()).unwrap();
                        }
                        if released.load(Ordering::Acquire) {
                            Poll::Ready(())
                        } else {
                            Poll::Pending
                        }
                    }));
                });
            }
            let wakers: Vec<_> = (0..n).map(|_| rx.recv_timeout(LIMIT).unwrap()).collect();
            let deadline = Instant::now() + LIMIT;
            while rt.metrics().parks < begin + n as u64 {
                thread::yield_now();
                assert!(Instant::now() < deadline);
            }
            for i in 0..256 {
                assert_eq!(rt.spawn(async move { i }).await.unwrap(), i);
            }
            let initial = rt.metrics();
            let usage = Usage::now();
            let start = Instant::now();
            let mut sum = 0usize;
            for i in 0..JOBS {
                let value = rt.spawn(async move { i }).await.unwrap();
                assert_eq!(i, value);
                sum += value;
            }
            let elapsed = start.elapsed().as_nanos();
            let cost = Usage::now().since(usage);
            let final_state = rt.metrics();
            let parks = final_state.parks - initial.parks;
            assert_eq!(final_state.spawns - initial.spawns, JOBS as u64);
            assert_eq!(final_state.polls - initial.polls, JOBS as u64);
            assert_eq!(sum, JOBS * (JOBS - 1) / 2);
            assert_eq!(polls.load(Ordering::Relaxed), n);
            released.store(true, Ordering::Release);
            for waker in wakers {
                waker.wake();
            }
            println!("waiters,jobs,checksum,wall_ns,user_us,sys_us,voluntary,involuntary,parks");
            println!(
                "{n},{JOBS},{sum},{elapsed},{},{},{},{},{parks}",
                cost.user_us, cost.sys_us, cost.voluntary, cost.involuntary
            );
        });
    });
    assert_eq!(polls.load(Ordering::Relaxed), 2 * n);
}
