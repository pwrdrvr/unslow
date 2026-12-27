//! Tests enter the actual armed state before racing a new publication.
use super::*;
use crate::{Builder, Runtime, spawn, worker_id};
use std::future::poll_fn;
use std::sync::mpsc;
use std::task::Poll;

const LIMIT: Duration = Duration::from_secs(2);

fn pool(owners: usize, threads: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(threads)
        .cpu_budget(owners)
        .check_interval(Duration::from_micros(250))
        .stall_threshold(Duration::from_millis(2))
        .build()
        .unwrap()
}

fn wait_armed(rt: &Runtime) {
    let core = &rt.handle().core;
    let start = Instant::now();
    loop {
        // Never wait for a queue lock with the watch lock held.
        let parked = {
            let idle = lock(&core.watch.idle);
            idle.armed && !idle.all()
        };
        if parked {
            return;
        }
        assert!(start.elapsed() < LIMIT, "did not reach quiescence");
        std::thread::sleep(Duration::from_millis(1));
    }
}

fn hold(rt: &Runtime) -> (mpsc::Sender<()>, crate::JoinHandle<()>) {
    let (started, ready) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let job = rt.spawn(async move {
        started.send(worker_id().unwrap()).unwrap();
        wait.recv_timeout(LIMIT * 3).unwrap();
    });
    assert_eq!(ready.recv_timeout(LIMIT).unwrap(), 0);
    (release, job)
}

#[test]
fn no_periodic_checks_without_a_waiter_and_new_inbox_work_breaks_the_sleep() {
    for (owners, workers) in [(1, 2), (2, 2)] {
        let rt = pool(owners, workers);
        let (release, job) = hold(&rt);
        if owners == 2 {
            assert_eq!(
                rt.block_on(rt.spawn(async { worker_id() })).unwrap(),
                Some(1)
            );
        }
        wait_armed(&rt);
        let before = rt.metrics().coordinator_checks;
        std::thread::sleep(Duration::from_millis(20));
        assert!(rt.metrics().coordinator_checks <= before + 2);
        let (send, recv) = mpsc::channel();
        let child = rt.spawn(async move { send.send(worker_id()).unwrap() });
        let worker = recv.recv_timeout(LIMIT);
        release.send(()).unwrap();
        assert_eq!(worker.unwrap(), Some(1));
        rt.block_on(job).unwrap();
        rt.block_on(child).unwrap();
        assert_eq!(rt.metrics().spawns, 1 + owners as u64);
        assert_eq!(rt.metrics().live, 0);
    }
}

#[test]
fn a_pending_child_woken_after_the_watch_parks_is_rescued() {
    let rt = pool(2, 2);
    let (send, recv) = mpsc::channel();
    let (done, finished) = mpsc::channel();
    let mut first = true;
    let child = rt.spawn(poll_fn(move |cx| {
        if std::mem::take(&mut first) {
            send.send(cx.waker().clone()).unwrap();
            Poll::Pending
        } else {
            done.send(worker_id()).unwrap();
            Poll::Ready(())
        }
    }));
    let saved = recv.recv_timeout(LIMIT).unwrap();
    assert_eq!(
        rt.block_on(rt.spawn(async { worker_id() })).unwrap(),
        Some(1)
    );
    let (release, blocked) = hold(&rt);
    wait_armed(&rt);
    saved.wake();
    let worker = finished.recv_timeout(LIMIT);
    release.send(()).unwrap();
    assert_eq!(worker.unwrap(), Some(1));
    rt.block_on(blocked).unwrap();
    rt.block_on(child).unwrap();
}

#[test]
fn a_late_nested_spawn_recalls_the_coordinator() {
    let rt = pool(2, 2);
    let (inside, entered) = mpsc::channel();
    let (signal, delay) = mpsc::channel();
    let (reply, result) = mpsc::channel();
    let parent = rt.spawn(async move {
        inside.send(()).unwrap();
        delay.recv_timeout(3 * LIMIT).unwrap();
        let child = spawn(async move { reply.send(worker_id()).unwrap() });
        assert_eq!(result.recv_timeout(LIMIT).unwrap(), Some(1));
        child.await.unwrap();
    });
    entered.recv_timeout(LIMIT).unwrap();
    wait_armed(&rt);
    signal.send(()).unwrap();
    rt.block_on(parent).unwrap();
}

#[test]
fn a_previously_idle_lane_restarts_sampling_and_shutdown_joins() {
    let rt = pool(2, 4);
    let (release, blocked) = hold(&rt);
    wait_armed(&rt);
    let (second, started) = mpsc::channel();
    let (finish, hold_two) = mpsc::channel();
    let other = rt.spawn(async move {
        second.send(worker_id()).unwrap();
        hold_two.recv_timeout(3 * LIMIT).unwrap();
    });
    assert_eq!(started.recv_timeout(LIMIT).unwrap(), Some(1));
    wait_armed(&rt);
    let (sent, received) = mpsc::channel();
    let rescued = rt.spawn(async move { sent.send(worker_id()).unwrap() });
    let destination = received.recv_timeout(LIMIT);
    release.send(()).unwrap();
    finish.send(()).unwrap();
    assert_eq!(destination.unwrap(), Some(2));
    rt.block_on(other).unwrap();
    rt.block_on(blocked).unwrap();
    rt.block_on(rescued).unwrap();
    drop(rt);
}

#[test]
fn cancellation_of_a_dormant_task_restarts_the_watch() {
    let rt = pool(2, 2);
    struct Signal(mpsc::Sender<Option<usize>>);
    impl Drop for Signal {
        fn drop(&mut self) {
            let _ = self.0.send(worker_id());
        }
    }
    let (tx, rx) = mpsc::channel();
    let (polled, first) = mpsc::channel();
    let signal = Signal(tx);
    let task = rt.spawn(async move {
        let _signal = signal;
        polled.send(()).unwrap();
        std::future::pending::<()>().await;
    });
    first.recv_timeout(LIMIT).unwrap();
    rt.block_on(rt.spawn(async {})).unwrap();
    let (release, running) = hold(&rt);
    wait_armed(&rt);
    task.abort();
    let result = rx.recv_timeout(LIMIT);
    release.send(()).unwrap();
    assert_eq!(result.unwrap(), Some(1));
    assert!(rt.block_on(task).unwrap_err().is_cancelled());
    rt.block_on(running).unwrap();
}

#[test]
fn a_self_wake_starts_a_new_observation_even_if_the_same_job_runs_again() {
    let rt = pool(1, 2);
    let (entered, turns) = mpsc::channel();
    let (release, resume) = mpsc::channel();
    let mut first = true;
    let job = rt.spawn(poll_fn(move |cx| {
        entered.send(worker_id()).unwrap();
        resume.recv_timeout(LIMIT * 3).unwrap();
        if std::mem::take(&mut first) {
            cx.waker().wake_by_ref();
            Poll::Pending
        } else {
            Poll::Ready(())
        }
    }));
    assert_eq!(turns.recv_timeout(LIMIT).unwrap(), Some(0));
    wait_armed(&rt);
    let before = rt.metrics().coordinator_checks;
    release.send(()).unwrap();
    assert_eq!(turns.recv_timeout(LIMIT).unwrap(), Some(0));
    wait_armed(&rt);
    assert!(rt.metrics().coordinator_checks > before);
    let (tx, rx) = mpsc::channel();
    let later = rt.spawn(async move { tx.send(worker_id()).unwrap() });
    let worker = rx.recv_timeout(LIMIT);
    release.send(()).unwrap();
    assert_eq!(worker.unwrap(), Some(1));
    rt.block_on(later).unwrap();
    rt.block_on(job).unwrap();
}

#[test]
fn a_blocking_section_can_lend_an_armed_empty_queue() {
    let rt = pool(1, 2);
    let (entered, first) = mpsc::channel();
    let (release, start) = mpsc::channel();
    let parent = rt.spawn(async move {
        entered.send(worker_id()).unwrap();
        start.recv_timeout(LIMIT * 3).unwrap();
        crate::task::block_in_place(|| {
            let (tx, rx) = mpsc::channel();
            let child = spawn(async move { tx.send(worker_id()).unwrap() });
            assert_eq!(rx.recv_timeout(LIMIT).unwrap(), Some(1));
            crate::block_on(child).unwrap();
        });
    });
    assert_eq!(first.recv_timeout(LIMIT).unwrap(), Some(0));
    wait_armed(&rt);
    release.send(()).unwrap();
    rt.block_on(parent).unwrap();
}

// Real lane operations with no driver threads. Pause at the boundary between
// sampling the stalled poll and committing to the indefinite wait.
fn empty_stall() -> (Arc<Core>, Balancer) {
    let config = crate::runtime::Config {
        threads: Default::default(),
        inbox_interval: 16,
        workers: 2,
        owners: 2,
        cpu_budget: 2,
        stall: Duration::from_millis(1),
        interval: Duration::from_millis(1),
        delay: Duration::from_millis(1),
        cooldown: Duration::from_millis(1),
        overload: 32,
        block_on_batching: true,
        peer_recovery: true,
        #[cfg(feature = "rt")]
        max_blocking: None,
    };
    let core = Core::new(
        config,
        #[cfg(feature = "rt")]
        None,
    );
    let lane = &core.lanes[0];
    lock(&lane.inbox).sleeping = false;
    {
        let mut q = lock(&lane.queue);
        lane.start(&mut q);
        q.stats.polls = 1;
        q.driver_polling = true;
    }
    let mut observer = Balancer::new(2);
    let now = Instant::now();
    assert!(!observer.check(&core, now));
    assert!(observer.check(&core, now + core.config.stall * 12));
    (core, observer)
}

#[test]
fn never_commit_on_a_stale_sample_or_an_unexamined_publication() {
    for path in 0..5 {
        let (core, watch) = empty_stall();
        let lane = &core.lanes[0];
        match path {
            0 => lock(&lane.queue).stats.polls += 1,
            1 => lock(&lane.queue).driver_polling = false,
            2 => assert!(lane.inject(async {}, &core.stopping).is_ok()),
            3 => assert!(core.submit(Some(0), async {}).is_ok()),
            4 => {
                let q = lock(&core.lanes[1].queue);
                assert!(!watch.arm_empty_polls(&core, &lock(&core.watch.idle)));
                drop(q);
                assert!(lock(&lane.queue).watch_armed);
                assert!(core.submit(Some(0), async {}).is_ok());
                assert!(!lock(&lane.queue).watch_armed);
            }
            _ => unreachable!(),
        }
        assert!(!watch.arm_empty_polls(&core, &lock(&core.watch.idle)));
        core.close();
    }
}

#[test]
fn a_driver_overtaking_the_inbox_notification_also_recalls_the_watch() {
    let (core, watch) = empty_stall();
    let lane = &core.lanes[0];
    {
        let mut idle = lock(&core.watch.idle);
        assert!(watch.arm_empty_polls(&core, &idle));
        idle.armed = true;
    }
    // Split the producer before its slow path. It consumed the inbox
    // sleep bit. The next driver drains the inbox first, setting pending
    // false, so that producer's later check can no longer call start().
    assert!(std::mem::take(&mut lock(&lane.inbox).sleeping));
    assert!(lane.inject(async {}, &core.stopping).is_ok());
    assert!(lock(&core.watch.idle).armed);
    lane.receive(&mut lock(&lane.queue), false);
    assert!(!lane.pending.load(Acquire));
    assert!(!lock(&core.watch.idle).armed);
    assert_eq!(lock(&lane.queue).depth(), 1);
    core.close();
}
