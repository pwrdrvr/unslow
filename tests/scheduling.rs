use std::sync::mpsc;
use std::time::{Duration, Instant};
use unslow::{Builder, block_on, spawn, worker_id, yield_now};

const LIMIT: Duration = Duration::from_secs(3);

fn builder() -> Builder {
    let mut b = Builder::new_multi_thread();
    b.check_interval(Duration::from_micros(200))
        .cooldown(Duration::from_millis(1))
        .stall_threshold(Duration::from_micros(600));
    b
}

#[test]
fn a_single_child_escapes_a_blocked_poll_before_release() {
    for (budget, factor) in [(1, 4), (2, 1)] {
        let rt = builder()
            .cpu_budget(budget)
            .threads_per_cpu(factor)
            .build()
            .unwrap();
        let (release, hold) = mpsc::channel();
        let (sent, got) = mpsc::channel();
        let parent = rt.spawn(async move {
            let from = worker_id().unwrap();
            let child = spawn(async move {
                let to = worker_id().unwrap();
                yield_now().await;
                assert_eq!(worker_id(), Some(to));
                let grandchild = spawn(async { worker_id().unwrap() });
                let grandchild_id = grandchild.await.unwrap();
                sent.send((from, to, grandchild_id)).unwrap();
                41
            });
            hold.recv_timeout(LIMIT * 2).unwrap();
            child.await.unwrap() + 1
        });
        let ids = got.recv_timeout(LIMIT);
        let snapshot = rt.metrics();
        release.send(()).unwrap();
        let (from, to, grandchild) = ids.expect("child was trapped behind its parent");
        assert_ne!(from, to);
        assert_eq!(to, grandchild);
        assert!(snapshot.stall_moves >= 1, "{snapshot:?}");
        assert_eq!(snapshot.handoffs, u64::from(factor > 1));
        assert_eq!(snapshot.batches, u64::from(factor == 1));
        assert_eq!(block_on(parent).unwrap(), 42);
        if factor > 1 {
            assert_eq!(
                block_on(rt.spawn(async { worker_id().unwrap() })).unwrap(),
                to
            );
        }
    }
}

#[test]
fn externally_woken_task_escapes_a_different_blocked_poll() {
    let rt = builder().cpu_budget(1).threads_per_cpu(2).build().unwrap();
    let (captured, got_waker) = mpsc::channel();
    let (done, got_done) = mpsc::channel();
    let mut first = true;
    let task = rt.spawn(std::future::poll_fn(move |cx| {
        if std::mem::take(&mut first) {
            captured.send(cx.waker().clone()).unwrap();
            std::task::Poll::Pending
        } else {
            done.send(worker_id().unwrap()).unwrap();
            std::task::Poll::Ready(())
        }
    }));
    let waker = got_waker.recv_timeout(LIMIT).unwrap();
    let (entered, got_entered) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let blocker = rt.spawn(async move {
        entered.send(worker_id().unwrap()).unwrap();
        hold.recv_timeout(LIMIT * 2).unwrap();
    });
    let original = got_entered.recv_timeout(LIMIT).unwrap();
    waker.wake();
    let other = got_done.recv_timeout(LIMIT);
    release.send(()).unwrap();
    assert_ne!(other.unwrap(), original);
    block_on(blocker).unwrap();
    block_on(task).unwrap();
    assert_eq!(rt.metrics().stall_moves, 1);
}

#[test]
fn no_progress_is_promised_if_every_worker_is_blocked() {
    let rt = builder().worker_threads(1).build().unwrap();
    let (sent, got) = mpsc::channel();
    let (release, hold) = mpsc::channel();
    let parent = rt.spawn(async move {
        let child = spawn(async { 42 });
        sent.send(child).unwrap();
        hold.recv_timeout(LIMIT).unwrap();
    });
    let child = got.recv_timeout(LIMIT).unwrap();
    assert!(!child.is_finished());
    assert_eq!(rt.metrics().queued, 1);
    release.send(()).unwrap();
    assert_eq!(block_on(child).unwrap(), 42);
    block_on(parent).unwrap();
    assert_eq!(rt.metrics().moves(), 0);
}

#[test]
fn pressure_and_age_split_a_batch_without_a_stall() {
    for depth_only in [true, false] {
        let rt = builder()
            .worker_threads(2)
            .stall_threshold(LIMIT)
            .overload_threshold(if depth_only { 8 } else { 1000 })
            .queue_delay(if depth_only {
                LIMIT
            } else {
                Duration::from_micros(500)
            })
            .cooldown(LIMIT)
            .build()
            .unwrap();
        let (release, hold) = mpsc::channel();
        let (sent, got) = mpsc::channel();
        let parent = rt.spawn(async move {
            let origin = worker_id().unwrap();
            let mut joins = Vec::new();
            for i in 0..64 {
                let sent = sent.clone();
                joins.push(spawn(async move {
                    if worker_id() != Some(origin) {
                        sent.send(i).unwrap();
                    }
                    i
                }));
            }
            hold.recv_timeout(LIMIT * 2).unwrap();
            let mut sum = 0;
            for join in joins {
                sum += join.await.unwrap();
            }
            sum
        });
        let moved = got.recv_timeout(LIMIT);
        release.send(()).unwrap();
        assert!(moved.is_ok(), "no progress on spare owner");
        assert_eq!(block_on(parent).unwrap(), (0..64).sum::<usize>());
        let m = rt.metrics();
        assert_eq!(m.batches, 1, "cooldown should prevent a second transfer");
        assert_eq!(m.stall_moves, 0);
        assert!(m.moves() >= 1 && m.moves() <= 32);
        assert_eq!(m.overload_moves > 0, depth_only);
        assert_eq!(m.delay_moves > 0, !depth_only);
    }
}

#[test]
fn idle_workers_and_coordinator_stay_parked() {
    let rt = builder().cpu_budget(2).threads_per_cpu(4).build().unwrap();
    assert_eq!(rt.block_on(rt.spawn(async { 23 })).unwrap(), 23);
    let deadline = Instant::now() + LIMIT;
    loop {
        let m = rt.metrics();
        if m.parks >= 8 && m.in_poll == 0 {
            break;
        }
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(1));
    }
    let before = rt.metrics();
    std::thread::sleep(Duration::from_millis(25));
    let after = rt.metrics();
    assert_eq!(after.coordinator_checks, before.coordinator_checks);
    assert_eq!(after.polls, before.polls);
    assert_eq!(after.moves(), 0);
}

#[test]
fn superseded_poll_can_spawn_after_two_takeovers() {
    let rt = builder().cpu_budget(1).threads_per_cpu(3).build().unwrap();
    let (release, hold) = mpsc::channel();
    let (release_child, hold_child) = mpsc::channel();
    let (entered, child_entered) = mpsc::channel();
    let (result, got) = mpsc::channel();
    let parent = rt.spawn(async move {
        let first = worker_id().unwrap();
        let child = spawn(async move {
            entered.send(worker_id().unwrap()).unwrap();
            hold_child.recv_timeout(LIMIT * 2).unwrap();
        });
        let second = child_entered.recv_timeout(LIMIT).unwrap();
        // The first worker is still in its original poll. It must publish
        // this task to the current generation before blocking again.
        let sibling = spawn(async move {
            result.send((first, second, worker_id().unwrap())).unwrap();
        });
        hold.recv_timeout(LIMIT * 2).unwrap();
        child.await.unwrap();
        sibling.await.unwrap();
    });
    let ids = got.recv_timeout(LIMIT);
    release.send(()).unwrap();
    release_child.send(()).unwrap();
    let (first, second, third) = ids.unwrap();
    assert_ne!(first, second);
    assert_ne!(first, third);
    assert_ne!(second, third);
    block_on(parent).unwrap();
    let m = rt.metrics();
    assert_eq!(m.handoffs, 2);
    assert_eq!((m.live, m.queued), (0, 0));
}

#[test]
fn blocked_driver_publishes_again_with_a_partial_batch_outstanding() {
    // No reserves. Keep the destination busy after its first transfer
    // so both the old FIFO and the next writer contain work at once.
    let rt = builder()
        .worker_threads(2)
        .overload_threshold(usize::MAX)
        .queue_delay(LIMIT)
        .build()
        .unwrap();
    let (release, hold) = mpsc::channel();
    let (entered, got_first) = mpsc::channel();
    let (resume, wait) = mpsc::channel();
    let (done, completed) = mpsc::channel();
    const N: usize = 900;
    let parent = rt.spawn(async move {
        let original = worker_id().unwrap();
        let first = done.clone();
        let first_child = spawn(async move {
            entered.send(()).unwrap();
            wait.recv_timeout(LIMIT).unwrap();
            first.send((0, worker_id().unwrap())).unwrap();
        });
        let mut joins = Vec::new();
        for i in 1..N {
            if i == 600 {
                got_first.recv_timeout(LIMIT).unwrap();
            }
            let done = done.clone();
            joins.push(spawn(async move {
                done.send((i, worker_id().unwrap())).unwrap();
            }));
        }
        resume.send(()).unwrap();
        hold.recv_timeout(LIMIT * 2).unwrap();
        first_child.await.unwrap();
        for join in joins {
            join.await.unwrap();
        }
        original
    });
    let mut seen = vec![false; N];
    let mut workers = Vec::new();
    let deadline = Instant::now() + LIMIT;
    for _ in 0..N {
        let (i, worker) = completed
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .unwrap();
        assert!(!std::mem::replace(&mut seen[i], true));
        workers.push(worker);
    }
    release.send(()).unwrap();
    let original = block_on(parent).unwrap();
    assert!(!workers.contains(&original));
    let m = rt.metrics();
    assert!(m.batches >= 4);
    assert_eq!(m.stall_moves, N as u64);
    assert_eq!((m.live, m.queued), (0, 0));
}

#[test]
fn sustained_overload_reaches_advertised_idle_owners_before_the_next_sample() {
    let rt = builder()
        .worker_threads(4)
        .check_interval(LIMIT * 3)
        .cooldown(LIMIT)
        .build()
        .unwrap();
    let deadline = Instant::now() + LIMIT;
    while rt.metrics().parks < 4 {
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(1));
    }
    let (release, hold) = mpsc::channel();
    let (send, recv) = mpsc::channel();
    let parent = rt.spawn(async move {
        let origin = worker_id().unwrap();
        let mut children = Vec::new();
        for _ in 0..512 {
            let send = send.clone();
            children.push(spawn(async move {
                if worker_id() != Some(origin) {
                    send.send(()).unwrap();
                }
            }));
        }
        hold.recv_timeout(LIMIT * 2).unwrap();
        for child in children {
            child.await.unwrap();
        }
    });
    // Even one long producer poll should be able to share multiple batches.
    for _ in 0..128 {
        recv.recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .unwrap();
    }
    release.send(()).unwrap();
    block_on(parent).unwrap();
    let stats = rt.metrics();
    assert_eq!(stats.coordinator_checks, 0);
    assert!(stats.batches >= 2);
    assert_eq!(stats.overload_moves, stats.batches * 64);
    assert_eq!(stats.stall_moves + stats.delay_moves, 0);
    assert_eq!(stats.spawns, 513);
}

#[test]
fn a_single_overloaded_poll_shares_before_sampling_and_keeps_a_local_share() {
    // A whole burst fits between samples. No later enqueue or coordinator
    // tick should be necessary. The first task on each owner waits so none
    // of the already selected owners can be advertised a second time.
    for (width, threshold, shares) in [
        (32, 32, 4),
        (49, 32, 4),
        (128, 32, 4),
        (129, 32, 4),
        (256, 32, 4),
    ] {
        let owners = 4;
        let rt = builder()
            .worker_threads(owners)
            .check_interval(LIMIT * 3)
            .overload_threshold(threshold)
            .build()
            .unwrap();
        let deadline = Instant::now() + LIMIT;
        while rt.metrics().parks < owners as u64 {
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(1));
        }
        let (sent, got) = mpsc::channel();
        let parent = rt.spawn(async move {
            let mut joins = Vec::new();
            for i in 0..width {
                let sent = sent.clone();
                joins.push(spawn(async move {
                    let (release, hold) = mpsc::channel::<()>();
                    sent.send((worker_id().unwrap(), release)).unwrap();
                    // Release by dropping the sender, including on failure.
                    let _ = hold.recv_timeout(LIMIT * 2);
                    i
                }));
            }
            let mut sum = 0;
            for join in joins {
                sum += join.await.unwrap();
            }
            sum
        });
        // Two turns on the producer establish nontrivial service time.
        for _ in 0..2 {
            let (_, release) = got.recv_timeout(LIMIT).unwrap();
            std::thread::sleep(Duration::from_millis(1));
            drop(release);
        }
        let mut busy = Vec::new();
        for _ in 0..shares {
            let (id, release) = got.recv_timeout(LIMIT).unwrap();
            assert!(!busy.iter().any(|&(other, _)| other == id));
            busy.push((id, release));
        }
        drop(busy);
        for _ in shares + 2..width {
            drop(got.recv_timeout(LIMIT).unwrap());
        }
        assert_eq!(block_on(parent).unwrap(), (0..width).sum::<usize>());
        let m = rt.metrics();
        assert!(m.batches >= (shares - 1) as u64);
        assert_eq!(m.overload_moves, m.batches * 2);
        assert!(m.overload_moves <= (width - 3) as u64);
        assert_eq!(
            (m.coordinator_checks, m.delay_moves, m.stall_moves),
            (0, 0, 0)
        );
    }
}

#[test]
fn below_threshold_poll_keeps_all_its_children() {
    for (width, threshold) in [(31, 32), (49, 50), (128, 129)] {
        let rt = builder()
            .worker_threads(4)
            .check_interval(LIMIT * 3)
            .overload_threshold(threshold)
            .build()
            .unwrap();
        block_on(rt.spawn(async move {
            let owner = worker_id();
            let children: Vec<_> = (0..width).map(|_| spawn(async { worker_id() })).collect();
            for child in children {
                assert_eq!(child.await.unwrap(), owner);
            }
        }))
        .unwrap();
        assert_eq!(rt.metrics().moves(), 0);
    }
}

#[test]
fn one_free_worker_reaches_siblings_behind_both_a_source_and_a_helper() {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};

    const WIDTH: usize = 32;
    let rt = builder()
        .worker_threads(3)
        .check_interval(Duration::from_millis(12))
        .build()
        .unwrap();
    let (blocked, trapped) = mpsc::channel();
    let (done, completed) = mpsc::channel();
    let parent = rt.spawn(async move {
        let owner = worker_id().unwrap();
        let helper_blocked = Arc::new(AtomicBool::new(false));
        let mut tasks = Vec::new();
        for id in 0..WIDTH {
            let helper = helper_blocked.clone();
            let blocked = blocked.clone();
            let done = done.clone();
            tasks.push(spawn(async move {
                let on_source = worker_id() == Some(owner);
                if id == WIDTH - 1 || id == 0 {
                    // The initial hot and FIFO turns establish the service sample.
                    std::thread::sleep(Duration::from_micros(80));
                } else if !on_source && !helper.swap(true, Ordering::Relaxed) {
                    let (release, hold) = mpsc::channel::<()>();
                    blocked.send((id, release)).unwrap();
                    let _ = hold.recv_timeout(LIMIT * 2);
                } else {
                    done.send(id).unwrap();
                }
                id
            }));
        }
        let mut tasks = tasks.into_iter();
        assert_eq!(tasks.next().unwrap().await.unwrap(), 0);
        // The parent resumes in the hot slot. Block it directly. A fast
        // helper is allowed to have drained every offered sibling already.
        let late = spawn(async move { done.send(WIDTH).unwrap() });
        let (release, hold) = mpsc::channel::<()>();
        blocked.send((0, release)).unwrap();
        let _ = hold.recv_timeout(LIMIT * 2);
        late.await.unwrap();
        for (id, task) in (1..WIDTH).zip(tasks) {
            assert_eq!(task.await.unwrap(), id);
        }
    });
    let a = trapped.recv_timeout(LIMIT).unwrap();
    let b = trapped.recv_timeout(LIMIT).unwrap();
    assert_ne!(a.0 == 0, b.0 == 0);
    let mut ids = vec![a.0, b.0];
    // Every other sibling must be reachable by the only free worker,
    // including entries already offered to the blocked helper.
    for _ in 0..WIDTH - 2 {
        ids.push(completed.recv_timeout(LIMIT).unwrap());
    }
    ids.sort_unstable();
    assert_eq!(ids, (0..WIDTH - 1).chain([WIDTH]).collect::<Vec<_>>());
    assert!(rt.metrics().stall_moves >= 2);
    drop((a, b));
    block_on(parent).unwrap();
}
