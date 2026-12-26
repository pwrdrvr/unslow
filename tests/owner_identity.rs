use tokio::runtime::{Builder, Handle, RuntimeFlavor};
use tokio::task::{self, JoinSet};
use unslow as tokio;

#[test]
fn failed_and_successful_joins_retain_task_identity() {
    let rt = Builder::new_multi_thread()
        .worker_threads(2)
        .build()
        .unwrap();
    let mut ok = rt.spawn(async { task::id() });
    let task_id = ok.id();
    assert_eq!(ok.abort_handle().id(), task_id);
    assert_eq!(rt.block_on(&mut ok).unwrap(), task_id);
    assert_eq!(ok.id(), task_id);
    let failed = rt.spawn(async { panic!("original panic") });
    let id = failed.id();
    assert_ne!(id, task_id);
    let err = rt.block_on(failed).unwrap_err();
    assert_eq!(err.id(), id);
    assert_eq!(
        *err.into_panic().downcast::<&str>().unwrap(),
        "original panic"
    );
    let mut set = JoinSet::new();
    let abort = set.spawn_on(std::future::pending::<()>(), rt.handle());
    abort.abort();
    let error = rt.block_on(set.join_next_with_id()).unwrap().unwrap_err();
    assert!(error.is_cancelled());
    assert_eq!(error.id(), abort.id());
    assert!(set.try_join_next_with_id().is_none());
    let handle = rt.handle().clone();
    drop(rt);
    let rejected = handle.spawn(async {});
    let id = rejected.id();
    assert_eq!(tokio::block_on(rejected).unwrap_err().id(), id);
}

#[test]
fn snapshot_and_live_metrics_have_distinct_lifetimes() {
    for mut builder in [Builder::new_current_thread(), Builder::new_multi_thread()] {
        let rt = builder.worker_threads(1).build().unwrap();
        let view = rt.metrics();
        assert_eq!(view.num_workers(), 1);
        let id = rt.handle().id();
        let task = rt.spawn(async move {
            assert_eq!(Handle::current().id(), id);
            task::yield_now().await;
            tokio::worker_id().unwrap()
        });
        assert_eq!(rt.block_on(task).unwrap(), 0);
        assert_eq!(view.spawns, 0);
        assert_eq!(view.spawned_tasks_count(), 1);
        assert_eq!(view.num_alive_tasks(), 0);
        assert_eq!(view.worker_poll_count(0), 2);
        let flavor = rt.handle().runtime_flavor();
        assert_eq!(
            matches!(flavor, RuntimeFlavor::CurrentThread),
            view.worker_threads == 0
        );
        drop(rt);
        assert_eq!(view.num_alive_tasks(), 0);
    }
}

#[cfg(feature = "tokio")]
#[test]
fn mixed_joins_across_owner_local_and_blocking_tasks() {
    for drivers in [false, true] {
        let mut builder = Builder::new_multi_thread();
        builder.worker_threads(1).max_blocking_threads(2);
        if drivers {
            builder.enable_all();
        }
        let rt = builder.build().unwrap();
        let local = task::LocalSet::new();
        let runtime = rt.handle().id();
        let stats = rt.metrics();
        local.block_on(&rt, async {
            let mut set = JoinSet::new();
            let owner = set.spawn(async {
                assert_eq!(tokio::worker_id(), Some(0));
                task::id()
            });
            let local = set.spawn_local(async {
                let rc = std::rc::Rc::new(task::id());
                task::yield_now().await;
                assert_eq!(tokio::worker_id(), None);
                *rc
            });
            let blocking = set.spawn_blocking(move || {
                assert_eq!(tokio::worker_id(), None);
                assert_eq!(Handle::current().id(), runtime);
                let job = tokio::spawn(async { tokio::worker_id() });
                assert_eq!(Handle::current().block_on(job).unwrap(), Some(0));
                task::id()
            });
            let mut ids = std::collections::HashSet::from([owner.id(), local.id(), blocking.id()]);
            assert_eq!(ids.len(), 3);
            while let Some(item) = set.join_next_with_id().await {
                let (key, value) = item.unwrap();
                assert_eq!(key, value);
                assert!(ids.remove(&key));
            }
            assert!(ids.is_empty());
        });
        assert_eq!(stats.spawned_tasks_count(), 2);
        let handle = rt.handle().clone();
        drop(rt);
        let rejected = handle.spawn_blocking(|| panic!("after shutdown"));
        assert!(tokio::block_on(rejected).unwrap_err().is_cancelled());
    }
}

#[cfg(feature = "tokio")]
#[test]
fn cooperative_operations_cannot_starve_a_sibling() {
    // A finite loop also fails safely if the budget is ever removed.
    use std::sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    };
    for mut builder in [Builder::new_current_thread(), Builder::new_multi_thread()] {
        let rt = builder.worker_threads(1).enable_all().build().unwrap();
        rt.block_on(async {
            tokio::spawn(async {
                let ran = Arc::new(AtomicBool::new(false));
                let flag = ran.clone();
                let sibling = tokio::spawn(async move { flag.store(true, Ordering::Release) });
                for _ in 0..10_000 {
                    if ran.load(Ordering::Acquire) {
                        break;
                    }
                    task::consume_budget().await;
                }
                assert!(ran.load(Ordering::Acquire));
                sibling.await.unwrap();
            })
            .await
            .unwrap();
        });
    }
}
