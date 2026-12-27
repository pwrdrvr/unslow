#![cfg(all(tokio_unstable, feature = "taskdump"))]

use std::future::{Future, pending, poll_fn};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, mpsc};
use std::task::{Context, Poll, Waker};
use std::time::Duration;
use unslow::{Builder, Handle, Runtime, worker_id};

const LIMIT: Duration = Duration::from_secs(3);

fn pool() -> Runtime {
    Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap()
}

fn check_pending<F: Future>(f: std::pin::Pin<&mut F>) {
    assert!(f.poll(&mut Context::from_waker(Waker::noop())).is_pending());
}

#[test]
fn no_waker_has_a_site_but_no_invented_frames() {
    let rt = pool();
    let job = rt.spawn(pending::<()>());
    let dump = rt.block_on(rt.handle().dump());
    let mut tasks = dump.tasks().iter();
    assert_eq!(tasks.len(), 1);
    let info = tasks.next().unwrap();
    assert_eq!(info.id(), job.id());
    assert!(info.trace().spawned_at().file().ends_with("taskdump.rs"));
    assert!(info.trace().backtrace().is_none());
    job.abort();
    assert!(rt.block_on(job).unwrap_err().is_cancelled());
    assert_eq!(rt.block_on(rt.handle().dump()).tasks().iter().len(), 0);
}

#[test]
fn concurrent_requests_share_one_real_poll_and_cancellation_is_local() {
    let rt = pool();
    let (inside, starting) = mpsc::channel();
    let (release, held) = mpsc::channel();
    let count = Arc::new(AtomicUsize::new(0));
    let active = count.clone();
    let task = rt.spawn(poll_fn(move |cx| {
        if active.fetch_add(1, Relaxed) == 0 {
            assert!(!Handle::is_tracing());
            inside.send(()).unwrap();
            held.recv_timeout(LIMIT).unwrap();
            return Poll::Pending;
        }
        assert!(Handle::is_tracing());
        assert_eq!(worker_id(), Some(0));
        std::hint::black_box(cx.waker().clone());
        Poll::Ready(9)
    }));
    starting.recv_timeout(LIMIT).unwrap();
    let mut cancelled = Box::pin(rt.handle().dump());
    let mut first = Box::pin(rt.handle().dump());
    let mut second = Box::pin(rt.handle().dump());
    check_pending(cancelled.as_mut());
    check_pending(first.as_mut());
    check_pending(second.as_mut());
    drop(cancelled);
    release.send(()).unwrap();
    for request in [first, second] {
        let dump = rt.block_on(request);
        let info = dump.tasks().iter().next().unwrap();
        assert_eq!(info.id(), task.id());
        assert!(info.trace().backtrace().is_some());
    }
    assert_eq!(rt.block_on(task).unwrap(), 9);
    assert_eq!(count.load(Relaxed), 2);
    assert!(!Handle::is_tracing());
}

#[test]
fn current_thread_shutdown_cancels_unpolled_requests() {
    let rt = Builder::new_current_thread().build().unwrap();
    let handle = rt.handle().clone();
    let task = rt.spawn(pending::<()>());
    let mut request = Box::pin(handle.dump());
    check_pending(request.as_mut());
    drop(rt);
    assert!(unslow::block_on(task).unwrap_err().is_cancelled());
    assert_eq!(unslow::block_on(request).tasks().iter().len(), 0);
    assert_eq!(unslow::block_on(handle.dump()).tasks().iter().len(), 0);
}

#[test]
fn polling_panic_restores_the_scope() {
    let rt = pool();
    let task = rt.spawn(poll_fn(|_| {
        assert!(!Handle::is_tracing(), "test panic");
        Poll::<()>::Pending
    }));
    let dump = rt.block_on(rt.handle().dump());
    assert_eq!(dump.tasks().iter().next().unwrap().id(), task.id());
    assert!(rt.block_on(task).unwrap_err().is_panic());
    let after = rt.spawn(async { Handle::is_tracing() });
    assert!(!rt.block_on(after).unwrap());
}

#[test]
fn inspecting_the_inspector_completes_on_the_same_worker() {
    let rt = pool();
    let inspector = rt.spawn(async {
        let id = unslow::task::id();
        let dump = Handle::current().dump().await;
        assert!(dump.tasks().iter().any(|t| t.id() == id));
        assert!(!Handle::is_tracing());
    });
    rt.block_on(inspector).unwrap();
}

#[test]
fn declaring_a_block_releases_a_request_already_in_flight() {
    let rt = pool();
    let (enter, active) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let task = rt.spawn(poll_fn(move |_| {
        if !Handle::is_tracing() {
            return Poll::Pending;
        }
        unslow::task::block_in_place(|| {
            unslow::task::block_in_place(|| {
                enter.send(()).unwrap();
                wait.recv_timeout(LIMIT).unwrap();
            })
        });
        Poll::Ready(17)
    }));
    let first = rt.block_on(rt.handle().dump());
    assert_eq!(first.tasks().iter().len(), 0);
    active.recv_timeout(LIMIT).unwrap();
    assert_eq!(rt.block_on(rt.handle().dump()).tasks().iter().len(), 0);
    release.send(()).unwrap();
    assert_eq!(rt.block_on(task).unwrap(), 17);
}

#[test]
fn idle_checkpoints_are_served_by_the_owner_and_are_not_jobs() {
    let rt = Builder::new_multi_thread()
        .worker_threads(8)
        .cpu_budget(2)
        .build()
        .unwrap();
    for _ in 0..6 {
        let dump = rt.block_on(rt.handle().dump());
        assert_eq!(dump.tasks().iter().len(), 0);
        let idle = dump.idle_workers();
        assert_eq!(idle.len(), 2);
        assert_ne!(idle[0].thread_id(), idle[1].thread_id());
        for (i, sample) in idle.iter().enumerate() {
            assert_eq!(sample.owner(), i);
            assert_eq!(sample.driver(), i);
            assert_ne!(sample.thread_id(), std::thread::current().id());
        }
    }
    let before = rt.metrics();
    assert_eq!((before.spawns, before.polls, before.moves()), (0, 0, 0));
    let actual = rt
        .block_on(rt.spawn(async { worker_id().unwrap() }))
        .unwrap();
    assert_eq!(actual, 0);
}

#[test]
fn checkpoint_during_a_park_callback_can_be_cancelled_by_close() {
    let (park, waiting) = mpsc::channel();
    let (release, stuck) = mpsc::channel();
    let stuck = std::sync::Mutex::new(stuck);
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .on_thread_park(move || {
            park.send(()).unwrap();
            stuck.lock().unwrap().recv_timeout(LIMIT).unwrap();
        })
        .build()
        .unwrap();
    waiting.recv_timeout(LIMIT).unwrap();
    let handle = rt.handle().clone();
    let mut request = Box::pin(handle.dump());
    check_pending(request.as_mut());
    rt.shutdown_background();
    let info = unslow::block_on(request);
    assert!(info.idle_workers().is_empty());
    release.send(()).unwrap();
}

#[test]
fn free_and_join_set_spawns_keep_the_application_site() {
    let rt = Builder::new_current_thread().build().unwrap();
    rt.block_on(async {
        let job = unslow::spawn(pending::<()>());
        let line = line!() - 1;
        let mut tasks = unslow::task::JoinSet::new();
        let other = tasks.spawn(pending::<()>());
        let other_line = line!() - 1;
        let dump = Handle::current().dump().await;
        assert_eq!(dump.tasks().iter().len(), 2);
        for (id, expected) in [(job.id(), line), (other.id(), other_line)] {
            let t = dump.tasks().iter().find(|t| t.id() == id).unwrap();
            let site = t.trace().spawned_at();
            assert_eq!((site.file(), site.line()), (file!(), expected));
        }
        job.abort();
    });
}

#[test]
fn work_arriving_during_an_idle_checkpoint_still_wakes_the_worker() {
    let (park, waiting) = mpsc::channel();
    let (release, stuck) = mpsc::channel();
    let stuck = std::sync::Mutex::new(Some(stuck));
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .on_thread_park(move || {
            if let Some(stuck) = stuck.lock().unwrap().take() {
                park.send(()).unwrap();
                stuck.recv_timeout(LIMIT).unwrap();
            }
        })
        .build()
        .unwrap();
    waiting.recv_timeout(LIMIT).unwrap();
    let handle = rt.handle().clone();
    let mut request = Box::pin(handle.dump());
    check_pending(request.as_mut());
    let (done, reply) = mpsc::channel();
    let job = rt.spawn(async move {
        done.send(worker_id()).unwrap();
    });
    release.send(()).unwrap();
    assert_eq!(reply.recv_timeout(LIMIT).unwrap(), Some(0));
    let info = unslow::block_on(request);
    assert_eq!(info.idle_workers().len(), 1);
    assert_eq!(info.tasks().iter().len(), 0);
    rt.block_on(job).unwrap();
    assert_eq!(rt.metrics().spawns, 1);
}

#[test]
fn last_cancelled_observer_leaves_a_normal_poll_and_a_reusable_slot() {
    let rt = Builder::new_current_thread().build().unwrap();
    let (send, received) = mpsc::channel();
    let task = rt.spawn(poll_fn(move |_| {
        send.send(Handle::is_tracing()).unwrap();
        Poll::<()>::Pending
    }));
    let mut request = Box::pin(rt.handle().dump());
    check_pending(request.as_mut());
    drop(request);
    let dump = rt.block_on(async {
        unslow::task::yield_now().await;
        assert!(!received.try_recv().unwrap());
        Handle::current().dump().await
    });
    assert!(received.try_recv().unwrap());
    assert_eq!(dump.tasks().iter().next().unwrap().id(), task.id());
    task.abort();
    assert!(rt.block_on(task).unwrap_err().is_cancelled());
}

#[test]
fn a_panicking_observer_cannot_stop_the_lane() {
    struct Broken;
    impl std::task::Wake for Broken {
        fn wake(self: Arc<Self>) {
            panic!("observer wake");
        }
    }

    let rt = Builder::new_current_thread().build().unwrap();
    let task = rt.spawn(pending::<()>());
    let mut request = Box::pin(rt.handle().dump());
    let waker = Waker::from(Arc::new(Broken));
    let mut cx = Context::from_waker(&waker);
    assert!(request.as_mut().poll(&mut cx).is_pending());
    let marker = rt.spawn(async { 42 });
    assert_eq!(rt.block_on(marker).unwrap(), 42);
    let dump = rt.block_on(request);
    assert!(dump.tasks().iter().any(|t| t.id() == task.id()));
    task.abort();
    assert!(rt.block_on(task).unwrap_err().is_cancelled());
}
