//! Construction and placement controls. This test is separate from imported
//! application bodies. Cargo calls the Unslow dependency tokio here.

use std::thread;
use tokio::runtime::{Builder, Handle, Runtime, RuntimeFlavor};

async fn check(flavor: RuntimeFlavor) {
    let handle = Handle::current();
    let home = handle.id();
    let root = thread::current().id();
    let view = handle.metrics();
    assert_eq!(handle.runtime_flavor(), flavor);
    assert!(tokio::worker_id().is_none());
    assert_eq!(view.spawned_tasks_count(), 0);
    let parent = tokio::spawn(async move {
        assert_eq!(Handle::current().id(), home);
        assert!(tokio::worker_id().is_some());
        assert_eq!(
            thread::current().id() == root,
            flavor == RuntimeFlavor::CurrentThread
        );
        let id = tokio::task::id();
        let carrier = upstream::task::try_id();
        assert_eq!(carrier.is_some(), flavor == RuntimeFlavor::CurrentThread);
        let child = tokio::spawn(async move {
            assert_eq!(Handle::current().id(), home);
            assert_eq!(upstream::task::try_id(), carrier);
            assert!(tokio::worker_id().is_some());
            let worker_id = tokio::task::id();
            assert_ne!(worker_id, id);
            tokio::time::sleep(std::time::Duration::from_millis(1)).await;
            assert_eq!(tokio::task::id(), worker_id);
            assert_eq!(Handle::current().id(), home);
            worker_id
        });
        let child_id = child.id();
        assert_eq!(child.await.unwrap(), child_id);
        id
    });
    let parent_id = parent.id();
    assert_eq!(parent.await.unwrap(), parent_id);
    assert_eq!(view.spawned_tasks_count(), 2);
    // A stock dependency calls its own spawn and runs on the driver.
    // Its application code can still cross back to an Unslow worker.
    let driver = upstream::runtime::Handle::current().id();
    upstream::spawn(async move {
        assert_eq!(upstream::runtime::Handle::current().id(), driver);
        assert!(upstream::task::try_id().is_some());
        assert!(tokio::worker_id().is_none());
        assert_eq!(Handle::current().id(), home);
        tokio::spawn(async move {
            assert!(tokio::worker_id().is_some());
            assert_eq!(Handle::current().id(), home);
        })
        .await
        .unwrap();
    })
    .await
    .unwrap();
    assert_eq!(view.spawned_tasks_count(), 3);
    assert_eq!(view.num_alive_tasks(), 0);
}

#[tokio::main(flavor = "current_thread")]
async fn main_current() {
    check(RuntimeFlavor::CurrentThread).await
}

#[tokio::main(flavor = "multi_thread", worker_threads = 2)]
async fn main_pool() {
    check(RuntimeFlavor::MultiThread).await
}

#[test]
fn main_macros() {
    main_current();
    main_pool();
}

#[tokio::test]
async fn default_test_macro() {
    check(RuntimeFlavor::CurrentThread).await
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn pool_test_macro() {
    check(RuntimeFlavor::MultiThread).await
}

#[test]
fn explicit_constructors() {
    for mut b in [Builder::new_current_thread(), Builder::new_multi_thread()] {
        let rt = b.worker_threads(2).enable_all().build().unwrap();
        rt.block_on(check(rt.handle().runtime_flavor()));
    }
    Runtime::new()
        .unwrap()
        .block_on(check(RuntimeFlavor::MultiThread));
}

#[test]
fn synchronous_entry_restores_both_handles() {
    let a = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let b = Builder::new_current_thread().enable_all().build().unwrap();
    assert!(Handle::try_current().is_err());
    let job = {
        let _outer = a.enter();
        let id = upstream::runtime::Handle::current().id();
        let job = {
            let _inner = b.handle().enter();
            assert_ne!(id, upstream::runtime::Handle::current().id());
            Handle::current().spawn(async { (Handle::current().id(), tokio::worker_id()) })
        };
        assert_eq!(Handle::current().id(), a.handle().id());
        assert_eq!(id, upstream::runtime::Handle::current().id());
        job
    };
    assert!(Handle::try_current().is_err());
    assert!(upstream::runtime::Handle::try_current().is_err());
    assert_eq!(b.block_on(job).unwrap(), (b.handle().id(), Some(0)));
}

#[test]
fn local_and_blocking_work_have_separate_executors() {
    let rt = tokio::runtime::LocalRuntime::new().unwrap();
    let id = rt.handle().id();
    let creator = thread::current().id();
    let views = rt.metrics();
    let data = std::rc::Rc::new(21_u64);
    let local = rt.spawn_local(async move {
        assert_eq!(Handle::current().id(), id);
        assert_eq!(thread::current().id(), creator);
        assert!(tokio::worker_id().is_none());
        assert!(upstream::task::try_id().is_some());
        let x = *data;
        tokio::spawn(async move {
            assert_eq!(tokio::worker_id(), Some(0));
            let answer = tokio::task::spawn_blocking(move || {
                assert_eq!(Handle::current().id(), id);
                assert!(tokio::worker_id().is_none());
                assert_ne!(thread::current().id(), creator);
                x * 2
            })
            .await
            .unwrap();
            assert_eq!(tokio::worker_id(), Some(0));
            answer
        })
        .await
        .unwrap()
    });
    assert_eq!(rt.block_on(local).unwrap(), 42);
    assert_eq!(views.spawned_tasks_count(), 1);
}

#[test]
fn current_guard_can_outlive_an_explicit_shutdown() {
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let id = rt.handle().id();
    let _entry = rt.enter();
    rt.shutdown_timeout(std::time::Duration::from_secs(3));
    assert_eq!(Handle::current().id(), id);
    let late = tokio::spawn(async { panic!("polled after shutdown") });
    assert!(Handle::current().block_on(late).unwrap_err().is_cancelled());
}
