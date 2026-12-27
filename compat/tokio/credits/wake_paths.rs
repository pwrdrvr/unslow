use std::future::poll_fn;
use std::sync::mpsc;
use std::task::{Poll, Waker};
use std::time::Duration;
use unslow::{Builder, Handle, Runtime, worker_id};

const LIMIT: Duration = Duration::from_secs(3);

fn pool(workers: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(workers)
        .cpu_budget(1)
        .enable_all()
        .build()
        .unwrap()
}

fn save(rt: &Runtime) -> (Waker, mpsc::Receiver<usize>, unslow::JoinHandle<usize>) {
    let (armed, waker) = mpsc::channel();
    let (result, done) = mpsc::channel();
    let id = rt.handle().id();
    let mut first = true;
    let task = rt.spawn(poll_fn(move |cx| {
        if std::mem::take(&mut first) {
            armed.send(cx.waker().clone()).unwrap();
            Poll::Pending
        } else {
            assert_eq!(Handle::current().id(), id);
            let worker = worker_id().unwrap();
            result.send(worker).unwrap();
            Poll::Ready(worker)
        }
    }));
    let saved = waker.recv_timeout(LIMIT).unwrap();
    // With a single lane this cannot be dequeued until the first poll returns.
    rt.block_on(rt.spawn(async {})).unwrap();
    (saved, done, task)
}

#[test]
fn consuming_a_waker_makes_work_visible_before_the_waking_poll_returns() {
    let rt = pool(2);
    let (saved, done, task) = save(&rt);
    let stale = saved.clone();
    let waker = rt.spawn(async move {
        let worker = worker_id().unwrap();
        saved.wake();
        let peer = done.recv_timeout(LIMIT).expect("no rescue");
        assert_ne!(worker, peer);
        peer
    });
    let destination = rt.block_on(waker).unwrap();
    assert_eq!(rt.block_on(task).unwrap(), destination);
    stale.wake();
    assert_eq!(rt.metrics().live, 0);
}

#[test]
fn physical_pool_controls_owned_wakes_across_an_entered_foreign_runtime() {
    let a = pool(1);
    let b = pool(1);
    let handle = b.handle().clone();
    let (saved, done, task) = save(&a);
    let job = a.spawn(async move {
        let _entered = handle.enter();
        saved.wake();
    });
    a.block_on(job).unwrap();
    assert_eq!(done.recv_timeout(LIMIT).unwrap(), 0);
    assert_eq!(a.block_on(task).unwrap(), 0);

    let (saved, done, task) = save(&a);
    let (enter, inside) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let held = a.spawn(async move {
        enter.send(()).unwrap();
        wait.recv_timeout(LIMIT).unwrap();
    });
    inside.recv_timeout(LIMIT).unwrap();
    b.block_on(b.spawn(async move {
        saved.wake();
    }))
    .unwrap();
    b.block_on(b.spawn(async {})).unwrap();
    assert!(!task.is_finished());
    release.send(()).unwrap();
    a.block_on(held).unwrap();
    assert_eq!(done.recv_timeout(LIMIT).unwrap(), 0);
    a.block_on(task).unwrap();
}

#[test]
fn closed_and_duplicate_wakes_do_not_reenter_the_queue() {
    let rt = pool(1);
    let other = pool(1);
    let (w, _, task) = save(&rt);
    let duplicate = w.clone();
    drop(rt);
    assert!(task.is_finished());
    let t = other.spawn(async move {
        duplicate.wake();
        w.wake_by_ref();
        w.wake();
    });
    other.block_on(t).unwrap();
    assert!(unslow::block_on(task).unwrap_err().is_cancelled());
    assert_eq!(other.metrics().polls, 1);
}

#[cfg(feature = "tokio")]
#[test]
fn one_worker_turn_gets_fresh_credit_on_each_poll() {
    let rt = pool(1);
    let mut samples = Vec::new();
    let work = rt.spawn(poll_fn(move |cx| {
        let mut spent = 0;
        while let Poll::Ready(g) = tokio::task::coop::poll_proceed(cx) {
            g.made_progress();
            spent += 1;
            if spent == 13 {
                unslow::task::block_in_place(|| ());
            }
            assert!(spent < 256);
        }
        samples.push(spent);
        if samples.len() == 513 {
            Poll::Ready(std::mem::take(&mut samples))
        } else {
            Poll::Pending
        }
    }));
    let counts = rt.block_on(work).unwrap();
    assert!(counts.iter().all(|&n| n == counts[0]));
    assert!(matches!(counts[0], 127 | 128));
    eprintln!("credits per turn = {}", counts[0]);
}

#[cfg(feature = "tokio")]
#[test]
fn allowances_after_a_yield_and_a_caught_panic_are_bounded() {
    let rt = pool(1);
    let mut rounds = Vec::new();
    let work = rt.spawn(poll_fn(move |cx| {
        let light = rounds.len().is_multiple_of(3);
        let mut spent = 0usize;
        while let Poll::Ready(g) = tokio::task::coop::poll_proceed(cx) {
            g.made_progress();
            spent += 1;
            if light && spent == 9 {
                cx.waker().wake_by_ref();
                break;
            }
            if rounds.len() == 4 && spent == 17 {
                let failed = std::panic::catch_unwind(|| {
                    unslow::task::block_in_place(|| panic!("expected"));
                });
                assert!(failed.is_err());
            }
            assert!(spent <= 128);
        }
        if light {
            assert_eq!(spent, 9);
        } else {
            assert!((127..=128).contains(&spent));
        }
        rounds.push(spent);
        if rounds.len() == 48 {
            Poll::Ready(std::mem::take(&mut rounds))
        } else {
            Poll::Pending
        }
    }));
    let counts = rt.block_on(work).unwrap();
    assert!(counts.chunks_exact(3).all(|group| group[2] == 128));
    eprintln!("turns after light work {:?}", &counts[0..9]);
}
