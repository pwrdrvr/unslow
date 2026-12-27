//! Local tasks run inline on a caller of the local set. This delegates
//! !Send storage and polling to Tokio, never an Unslow pool lane.
use super::{JoinHandle, LocalEnterGuard, identity};
use crate::Runtime;
use crate::context::with_local;
use std::future::{Future, poll_fn};
use std::pin::{Pin, pin};
use std::task::{Context, Poll};

/// Spawn on the local set entered on this thread. Panics outside a local set.
#[track_caller]
pub fn spawn_local<F>(future: F) -> JoinHandle<F::Output>
where
    F: Future + 'static,
    F::Output: 'static,
{
    JoinHandle::driver(tokio::task::spawn_local(future))
}

/// A set of `!Send` tasks driven on one thread. Ordinary `spawn` calls
/// made inside these tasks still target the entered Unslow runtime.
#[derive(Debug)]
pub struct LocalSet(Option<tokio::task::LocalSet>);

impl Default for LocalSet {
    fn default() -> Self {
        Self(Some(tokio::task::LocalSet::new()))
    }
}

impl Drop for LocalSet {
    fn drop(&mut self) {
        // Cancelling an unpolled local task can run arbitrary destructors.
        with_local(|| drop(self.0.take()));
    }
}

impl LocalSet {
    fn inner(&self) -> &tokio::task::LocalSet {
        self.0.as_ref().unwrap()
    }

    /// Create a local set bound to the current thread.
    pub fn new() -> Self {
        Self::default()
    }

    /// Enter this set for `spawn_local` without polling it.
    pub fn enter(&self) -> LocalEnterGuard {
        self.inner().enter()
    }

    /// Spawn a local task, retaining it when this set is not being driven.
    #[track_caller]
    pub fn spawn_local<F>(&self, future: F) -> JoinHandle<F::Output>
    where
        F: Future + 'static,
        F::Output: 'static,
    {
        JoinHandle::driver(self.inner().spawn_local(future))
    }

    /// Run local tasks alongside the supplied root future on this caller.
    #[track_caller]
    pub fn block_on<F: Future>(&self, rt: &Runtime, future: F) -> F::Output {
        crate::context::assert_can_block();
        rt.block_on(self.run_until(future))
    }

    /// Drive this set until the supplied future completes.
    pub async fn run_until<F: Future>(&self, future: F) -> F::Output {
        // Leave a surrounding owner identity visible to the passed future
        // but keep it out of independently scheduled local tasks.
        let mut future = pin!(future);
        let caller = std::cell::Cell::new(None);
        let root = poll_fn(|cx| {
            let _id = identity::replace(caller.get());
            future.as_mut().poll(cx)
        });
        let mut run = pin!(self.inner().run_until(root));
        poll_fn(|cx| {
            caller.set(identity::current());
            let _id = identity::replace(None);
            with_local(|| run.as_mut().poll(cx))
        })
        .await
    }

    /// Identifier of the underlying local scheduler.
    pub fn id(&self) -> tokio::runtime::Id {
        self.inner().id()
    }

    /// Configure local task panic handling.
    #[cfg(tokio_unstable)]
    pub fn unhandled_panic(&mut self, behavior: crate::runtime::UnhandledPanic) -> &mut Self {
        self.0.as_mut().unwrap().unhandled_panic(behavior);
        self
    }
}

impl Future for LocalSet {
    type Output = ();
    fn poll(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<()> {
        let _id = identity::replace(None);
        with_local(|| Pin::new(self.0.as_mut().unwrap()).poll(cx))
    }
}
