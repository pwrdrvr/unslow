//! Drive real tasks through poll boundaries. No worker sleeps or test hooks.

use std::cell::Cell;
use std::future::poll_fn;
use std::marker::PhantomPinned;
use std::pin::Pin;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, Barrier, mpsc};
use std::task::{Context, Poll, Wake, Waker};
use std::thread;
use std::time::Duration;
use unslow::{Builder, Runtime, block_on, worker_id};

const LIMIT: Duration = Duration::from_secs(3);

fn runtime(workers: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(workers)
        .build()
        .unwrap()
}

struct CountDrop(Arc<AtomicUsize>);
impl Drop for CountDrop {
    fn drop(&mut self) {
        self.0.fetch_add(1, SeqCst);
    }
}

struct Signal(mpsc::Sender<()>);
impl Wake for Signal {
    fn wake(self: Arc<Self>) {
        self.0.send(()).unwrap();
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Action {
    Notify,
    Abort,
    Close,
}

#[derive(Clone, Copy, Debug)]
enum Outcome {
    Pending,
    Ready,
    Panic,
}

#[test]
fn all_orders_of_wake_abort_and_shutdown_during_poll() {
    // Every nonempty ordered subset, applied while the poll right is held.
    // One notification alone must arrange a second poll after Pending.
    // Either cancellation source must instead arrange destruction, even
    // when the runtime has detached its workers and discarded its queues.
    fn visit(actions: &mut Vec<Action>) {
        for next in [Action::Notify, Action::Abort, Action::Close] {
            if !actions.contains(&next) {
                actions.push(next);
                exercise(actions);
                visit(actions);
                actions.pop();
            }
        }
    }
    visit(&mut Vec::new());
}

fn exercise(actions: &[Action]) {
    for outcome in [Outcome::Pending, Outcome::Ready, Outcome::Panic] {
        let rt = runtime(1);
        let drops = Arc::new(AtomicUsize::new(0));
        let guard = CountDrop(drops.clone());
        let (entered, started) = mpsc::channel();
        let (resume, hold) = mpsc::channel();
        let mut polls = 0;
        let mut task = rt.spawn(poll_fn(move |cx| {
            let _keep = &guard;
            polls += 1;
            if polls > 1 {
                return Poll::Ready(polls);
            }
            entered.send(cx.waker().clone()).unwrap();
            hold.recv_timeout(2 * LIMIT).unwrap();
            match outcome {
                Outcome::Pending => Poll::Pending,
                Outcome::Ready => Poll::Ready(polls),
                Outcome::Panic => panic!("poll failure"),
            }
        }));
        let mut rt = Some(rt);
        let stale = started.recv_timeout(LIMIT).unwrap();
        let abort = task.abort_handle();
        let (signal, done) = mpsc::channel();
        let waiter = Waker::from(Arc::new(Signal(signal)));
        let mut cx = Context::from_waker(&waiter);
        assert!(Pin::new(&mut task).poll(&mut cx).is_pending());
        for action in actions {
            match action {
                Action::Notify => stale.wake_by_ref(),
                Action::Abort => abort.abort(),
                Action::Close => rt.take().unwrap().shutdown_background(),
            }
            assert_eq!(drops.load(SeqCst), 0);
            assert!(!task.is_finished());
        }
        resume.send(()).unwrap();
        done.recv_timeout(LIMIT)
            .unwrap_or_else(|e| panic!("{outcome:?} {actions:?}: {e}"));
        assert!(abort.is_finished());
        stale.wake();
        abort.abort();
        assert_eq!(drops.load(SeqCst), 1);
        let Poll::Ready(result) = Pin::new(&mut task).poll(&mut cx) else {
            panic!("join wake without result: {outcome:?} {actions:?}");
        };
        match outcome {
            Outcome::Ready => assert_eq!(result.unwrap(), 1),
            Outcome::Panic => {
                let payload = result.unwrap_err().into_panic();
                assert_eq!(*payload.downcast::<&str>().unwrap(), "poll failure");
            }
            Outcome::Pending if actions == [Action::Notify] => assert_eq!(result.unwrap(), 2),
            Outcome::Pending => assert!(result.unwrap_err().is_cancelled()),
        }
    }
}

#[test]
fn one_wake_per_pending_across_the_suspend_race() {
    const ROUNDS: usize = 2048;
    let rt = runtime(2);
    let (offer, turns) = mpsc::channel();
    let mut round = 0;
    let task = rt.spawn(poll_fn(move |cx| {
        offer.send((round, cx.waker().clone())).unwrap();
        if round == ROUNDS {
            return Poll::Ready(round);
        }
        round += 1;
        Poll::Pending
    }));
    // No acknowledgement before Pending. A wake can land on either side
    // of suspend, but losing even one stalls the next receive.
    for expected in 0..=ROUNDS {
        let (turn, waker) = turns.recv_timeout(LIMIT).unwrap();
        assert_eq!(turn, expected);
        if turn % 2 == 0 {
            waker.wake();
        } else {
            waker.wake_by_ref();
        }
    }
    assert_eq!(block_on(task).unwrap(), ROUNDS);
}

#[test]
fn wake_abort_detach_and_shutdown_contend_for_the_same_tasks() {
    const TASKS: usize = 128;
    let rt = Builder::new_multi_thread()
        .cpu_budget(2)
        .threads_per_cpu(2)
        .build()
        .unwrap();
    let handle = rt.handle().clone();
    let mut drops = Vec::new();
    let (saved, ready) = mpsc::channel();
    let mut joins = Vec::new();
    let mut aborts = Vec::new();
    for _ in 0..TASKS {
        let guard = CountDrop(Arc::new(AtomicUsize::new(0)));
        drops.push(guard.0.clone());
        let mut first = Some(saved.clone());
        let task = rt.spawn(poll_fn(move |cx| {
            let _keep = &guard;
            if let Some(tx) = first.take() {
                tx.send(cx.waker().clone()).unwrap();
            }
            Poll::<()>::Pending
        }));
        aborts.push(task.abort_handle());
        joins.push(task);
    }
    let wakers: Vec<_> = (0..TASKS)
        .map(|_| ready.recv_timeout(LIMIT).unwrap())
        .collect();
    let detached = joins.split_off(TASKS / 2);
    let start = Barrier::new(4);
    thread::scope(|s| {
        s.spawn(|| {
            start.wait();
            for w in &wakers {
                w.wake_by_ref();
                w.wake_by_ref();
            }
        });
        s.spawn(|| {
            start.wait();
            for abort in aborts.iter().rev() {
                abort.abort();
            }
        });
        s.spawn(|| {
            start.wait();
            drop(detached);
        });
        start.wait();
        drop(rt);
    });
    // Keep every waker and abort handle alive past shutdown. They must
    // neither retain the futures nor resubmit work to the closed queues.
    assert!(drops.iter().all(|n| n.load(SeqCst) == 1));
    assert!(aborts.iter().all(|a| a.is_finished()));
    for w in wakers {
        w.wake();
    }
    for join in joins {
        assert!(block_on(join).unwrap_err().is_cancelled());
    }
    let m = handle.metrics();
    assert_eq!((m.live, m.queued, m.in_poll), (0, 0, 0));
}

// Send but neither Sync nor Unpin. Moving the poll right to another
// worker must keep the allocation pinned, including during cancellation.
struct Pinned {
    address: Cell<Option<usize>>,
    turns: mpsc::Sender<(usize, Waker)>,
    _pin: PhantomPinned,
}

impl Future for Pinned {
    type Output = ();

    fn poll(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<()> {
        let here = std::ptr::from_ref(self.as_ref().get_ref()).addr();
        if let Some(first) = self.address.replace(Some(here)) {
            assert_eq!(first, here);
        }
        self.turns
            .send((worker_id().unwrap(), cx.waker().clone()))
            .unwrap();
        Poll::Pending
    }
}

impl Drop for Pinned {
    fn drop(&mut self) {
        assert_eq!(self.address.get(), Some(std::ptr::from_ref(self).addr()));
    }
}

#[test]
fn repeated_rescue_preserves_pin_and_updates_the_wake_destination() {
    let rt = runtime(2);
    let (turns, observed) = mpsc::channel();
    let task = rt.spawn(Pinned {
        address: Cell::new(None),
        turns,
        _pin: PhantomPinned,
    });
    let (mut owner, mut wake) = observed.recv_timeout(LIMIT).unwrap();
    // External submissions alternate between the two owners. Skip the
    // other owner once, then each blocker lands on the new poll owner.
    block_on(rt.spawn(async {})).unwrap();
    for _ in 0..5 {
        // Pinned sends the waker *inside* poll. If that thread is descheduled
        // before it returns Pending, its new blocker is itself eligible for
        // rescue. Wait for this poll to leave before arranging the next stall.
        let start = std::time::Instant::now();
        while rt.metrics().in_poll != 0 {
            assert!(start.elapsed() < LIMIT);
            thread::yield_now();
        }
        let (entered, blocked) = mpsc::channel();
        let (release, hold) = mpsc::channel();
        let blocker = rt.spawn(async move {
            entered.send(worker_id().unwrap()).unwrap();
            hold.recv_timeout(2 * LIMIT).unwrap();
        });
        assert_eq!(blocked.recv_timeout(LIMIT).unwrap(), owner);
        wake.wake();
        let (next, again) = observed.recv_timeout(LIMIT).unwrap();
        assert_ne!(next, owner);
        release.send(()).unwrap();
        block_on(blocker).unwrap();

        // With neither worker blocked, the wake must follow the new owner.
        again.wake_by_ref();
        (owner, wake) = observed.recv_timeout(LIMIT).unwrap();
        assert_eq!(owner, next);
    }
    // An odd number of transfers leaves the task away from its home slab.
    drop(rt);
    wake.wake();
    assert!(task.is_finished());
    assert!(block_on(task).unwrap_err().is_cancelled());
}
