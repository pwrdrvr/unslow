use std::cell::OnceCell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::mpsc;
use std::thread;
use unslow::{Builder, Handle, JoinHandle, block_on, spawn};

#[test]
fn missing_context_drops_the_future_outside_the_tls_borrow() {
    struct Reenter(Handle, mpsc::Sender<bool>);
    impl Drop for Reenter {
        fn drop(&mut self) {
            // Catch a second panic here so the test can report the failure
            // instead of aborting the process while spawn is unwinding.
            let ok = catch_unwind(AssertUnwindSafe(|| self.0.block_on(async {}))).is_ok();
            let _ = self.1.send(ok);
        }
    }

    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let (tx, rx) = mpsc::channel();
    let guard = Reenter(rt.handle().clone(), tx);
    let rejected = catch_unwind(AssertUnwindSafe(|| spawn(async move { drop(guard) })));
    assert!(rejected.is_err(), "spawn requires a runtime context");
    assert!(rx.try_recv().unwrap(), "destructor could not enter runtime");
}

#[test]
fn a_handle_can_submit_from_an_external_thread_destructor() {
    struct OnExit(Handle, mpsc::Sender<Option<JoinHandle<u32>>>);
    impl Drop for OnExit {
        fn drop(&mut self) {
            // A panic escaping a thread-local destructor aborts the process.
            let job = catch_unwind(AssertUnwindSafe(|| self.0.spawn(async { 42 })));
            let _ = self.1.send(job.ok());
        }
    }

    thread_local! {
        static AT_EXIT: OnceCell<OnExit> = const { OnceCell::new() };
    }
    let rt = Builder::new_multi_thread()
        .worker_threads(1)
        .build()
        .unwrap();
    let (tx, rx) = mpsc::channel();
    let handle = rt.handle().clone();
    thread::spawn(move || {
        // Initialize our key first so it outlives the runtime context key.
        AT_EXIT.with(|slot| {
            slot.get_or_init(|| OnExit(handle, tx));
        });
        assert!(Handle::try_current().is_none());
    })
    .join()
    .unwrap();
    let job = rx
        .try_recv()
        .unwrap()
        .expect("spawn panicked at thread exit");
    assert_eq!(block_on(job).unwrap(), 42);
}
