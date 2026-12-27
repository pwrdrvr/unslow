//! One count per original admission, even after a task changes lanes.
use std::future::pending;
use std::sync::{Arc, Barrier, mpsc};
use std::time::Duration;
use unslow::{Builder, Runtime, block_on, spawn};

const LIMIT: Duration = Duration::from_secs(5);

fn pool(owners: usize) -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(owners)
        .cpu_budget(owners)
        .build()
        .unwrap()
}

#[test]
fn an_inbox_and_local_admissions_publish_once() {
    let rt = Builder::new_current_thread().build().unwrap();
    let live = rt.metrics();
    let sleeper = rt.spawn(pending::<()>());
    assert_eq!(live.global_queue_depth(), 1);
    assert_eq!(live.num_alive_tasks(), 1);
    assert_eq!(live.spawned_tasks_count(), 1);
    assert_eq!(live.remote_schedule_count(), 1);
    rt.block_on(async {
        let view = live.clone();
        let parent = spawn(async move {
            let child = spawn(async { 123 });
            assert_eq!(view.spawned_tasks_count(), 3);
            assert_eq!(view.num_alive_tasks(), 3);
            child.await.unwrap()
        });
        assert_eq!(live.num_alive_tasks(), 2);
        assert_eq!(parent.await.unwrap(), 123);
    });
    assert_eq!(live.remote_schedule_count(), 1);
    assert_eq!(live.spawned_tasks_count(), 3);
    assert_eq!(live.num_alive_tasks(), 1);
    assert_eq!(rt.metrics().live, 1);
    drop(rt);
    assert_eq!(live.num_alive_tasks(), 0);
    assert!(block_on(sleeper).unwrap_err().is_cancelled());
    assert_eq!(live.spawned_tasks_count(), 3);
    assert_eq!(live.spawns, 0);
}

#[test]
fn suspended_anchor_survives_concurrent_arrivals_and_retirements() {
    // Only one child and one external join can be outstanding beside
    // the permanent job and the parent. No sampling order should turn
    // this into zero, or more than four, on the single owner.
    let rt = pool(1);
    let view = rt.metrics();
    let anchor = rt.spawn(pending::<()>());
    block_on(rt.spawn(async {})).unwrap();
    assert_eq!(view.num_alive_tasks(), 1);
    let start = Arc::new(Barrier::new(3));
    let go = start.clone();
    let count = if cfg!(miri) { 12 } else { 4096 };
    let parent = rt.spawn(async move {
        go.wait();
        for n in 0..count {
            assert_eq!(spawn(async move { n }).await.unwrap(), n);
        }
    });
    let h = rt.handle().clone();
    let go = start.clone();
    let producer = std::thread::spawn(move || {
        go.wait();
        for n in 0..count {
            assert_eq!(block_on(h.spawn(async move { n })).unwrap(), n);
        }
    });
    start.wait();
    let mut last = 3;
    let mut reads = 0_usize;
    loop {
        let sampled = view.num_alive_tasks();
        assert!((1..=4).contains(&sampled), "live = {sampled}");
        let accepted = view.spawned_tasks_count();
        assert!(accepted >= last);
        last = accepted;
        reads += 1;
        if producer.is_finished() && parent.is_finished() {
            break;
        }
        if reads.is_multiple_of(64) {
            std::thread::yield_now();
        }
    }
    producer.join().unwrap();
    block_on(parent).unwrap();
    assert_eq!(view.spawned_tasks_count(), 3 + 2 * count);
    assert_eq!(view.spawned_tasks_count(), rt.metrics().spawns);
    assert_eq!(view.num_alive_tasks(), 1);
    anchor.abort();
    assert!(block_on(anchor).unwrap_err().is_cancelled());
    assert_eq!(view.num_alive_tasks(), 0);
}

#[test]
fn concurrent_injectors_cannot_overwrite_each_others_counts() {
    let rt = pool(4);
    let view = rt.metrics();
    let jobs = if cfg!(miri) { 4 } else { 512 };
    let submitters: Vec<_> = (0..8)
        .map(|_| {
            let h = rt.handle().clone();
            std::thread::spawn(move || {
                for _ in 0..jobs {
                    drop(h.spawn(pending::<()>()));
                }
            })
        })
        .collect();
    for producer in submitters {
        producer.join().unwrap();
    }
    let accepted = jobs * 8;
    assert_eq!(view.spawned_tasks_count(), accepted as u64);
    assert_eq!(view.num_alive_tasks(), accepted);
    assert_eq!(rt.metrics().live, accepted);
    drop(rt);
    assert_eq!(view.spawned_tasks_count(), accepted as u64);
    assert_eq!(view.num_alive_tasks(), 0);
}

#[test]
fn a_rescued_child_is_charged_to_its_original_owner() {
    let rt = pool(2);
    let view = rt.metrics();
    let (tx, rx) = mpsc::channel();
    let (arrive, started) = mpsc::channel();
    let (release, gate) = mpsc::channel();
    let parent = rt.spawn(async move {
        let here = unslow::worker_id().unwrap();
        let child = spawn(async move {
            assert_ne!(unslow::worker_id(), Some(here));
            tx.send(()).unwrap();
            arrive.send(()).unwrap();
            gate.recv_timeout(LIMIT).unwrap();
        });
        // Do not free this owner until the other has run the child.
        rx.recv_timeout(LIMIT).unwrap();
        child.await.unwrap();
    });
    started.recv_timeout(LIMIT).unwrap();
    assert_eq!(view.num_alive_tasks(), 2);
    assert_eq!(view.spawned_tasks_count(), 2);
    release.send(()).unwrap();
    rt.block_on(parent).unwrap();
    assert_eq!(view.num_alive_tasks(), 0);
    assert_eq!(view.spawned_tasks_count(), 2);
    assert_eq!(rt.metrics().spawns, 2);
}
