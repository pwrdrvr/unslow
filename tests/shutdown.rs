use std::future::{pending, poll_fn};
use std::sync::mpsc;
use std::task::Poll;
use std::thread;
use std::time::{Duration, Instant};
use unslow::{Builder, Handle, block_on, spawn};

const LIMIT: Duration = Duration::from_secs(3);

fn wait_idle(handle: &Handle) {
    let deadline = Instant::now() + LIMIT;
    loop {
        let m = handle.metrics();
        if m.in_poll == 0 && m.queued == 0 {
            return;
        }
        assert!(Instant::now() < deadline, "did not drain: {m:?}");
        thread::yield_now();
    }
}

#[test]
fn closing_a_deep_chain_does_not_recurse_through_join_wakers() {
    // FIFO admission puts the child in the slab before its parent. Cancelling
    // the child wakes the parent, which must wait its own turn in the sweep.
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let handle = rt.handle().clone();
    let depth = if cfg!(miri) { 8 } else { 8192 };
    let mut child = rt.spawn(pending::<()>());
    for _ in 0..depth {
        child = rt.spawn(async move {
            let _ = child.await;
        });
    }
    block_on(rt.spawn(async {})).unwrap();
    wait_idle(&handle);
    assert_eq!(handle.metrics().live, depth + 1);
    drop(rt);
    assert!(block_on(child).unwrap_err().is_cancelled());
    assert_eq!(handle.metrics().live, 0);
}

#[test]
fn shutdown_stops_all_owners_before_calling_user_destructors() {
    struct HoldDrop(mpsc::Sender<()>, mpsc::Receiver<()>);
    impl Drop for HoldDrop {
        fn drop(&mut self) {
            self.0.send(()).unwrap();
            let _ = self.1.recv_timeout(2 * LIMIT);
        }
    }

    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .stall_threshold(4 * LIMIT)
        .build()
        .unwrap();
    let handle = rt.handle().clone();
    let (dropping, entered) = mpsc::channel();
    let (finish, hold) = mpsc::channel();
    let guard = HoldDrop(dropping, hold);
    let dormant = rt.spawn(async move {
        let _guard = guard;
        pending::<()>().await
    });
    wait_idle(&handle);

    // Owner 1 suspends the parent, then starts a poll with one unclaimed
    // child behind it. No poll can start on that owner until we release it.
    let (saved, wake) = mpsc::channel();
    let (send, queued) = mpsc::channel();
    let (resume, blocked) = mpsc::channel();
    let mut gate = Some((send, blocked));
    let suspended = rt.spawn(poll_fn(move |cx| {
        if let Some((send, blocked)) = gate.take() {
            let running = spawn(async move {
                send.send(spawn(async {})).unwrap();
                blocked.recv_timeout(2 * LIMIT).unwrap();
                42
            });
            saved.send((cx.waker().clone(), running)).unwrap();
            Poll::Pending
        } else {
            Poll::Ready(())
        }
    }));
    let (waker, running) = wake.recv_timeout(LIMIT).unwrap();
    let child = queued.recv_timeout(LIMIT).unwrap();
    let shutdown = thread::spawn(move || drop(rt));
    entered.recv_timeout(LIMIT).unwrap();

    // Shutdown is already observable. While owner 0's destructor is on the
    // stack, return the in-flight poll and wake a sleeper on owner 1.
    let rejected = handle.spawn(async {});
    assert!(rejected.is_finished());
    assert!(block_on(rejected).unwrap_err().is_cancelled());
    waker.wake();
    resume.send(()).unwrap();
    wait_idle(&handle);
    finish.send(()).unwrap();
    shutdown.join().unwrap();

    assert_eq!(block_on(running).unwrap(), 42);
    let cancelled = [dormant, suspended, child].map(|task| {
        assert!(task.is_finished());
        block_on(task).is_err_and(|e| e.is_cancelled())
    });
    assert_eq!(cancelled, [true; 3], "dormant, suspended, queued");
}
