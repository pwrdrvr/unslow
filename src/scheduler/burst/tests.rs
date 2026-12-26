use super::*;
use crate::runtime::Config;
use std::sync::Arc;

// Drive real admission and transfer paths without starting any threads.
// The test represents the producer's first poll on lane zero.
fn pool(owners: usize) -> Arc<Core> {
    let config = Config {
        workers: owners,
        owners,
        cpu_budget: owners,
        stall: Duration::from_millis(1),
        interval: Duration::from_millis(1),
        delay: Duration::from_millis(1),
        cooldown: Duration::from_millis(1),
        overload: 32,
    };
    let core = Core::new(
        config,
        #[cfg(feature = "tokio")]
        None,
    );
    {
        let mut source = lock(&core.lanes[0].queue);
        source.stats.polls = 1;
        source.driver_polling = true;
    }
    core
}

fn submit(core: &Core, n: usize) {
    for _ in 0..n {
        assert!(core.submit(Some(0), async {}).is_ok());
    }
}

#[test]
fn only_the_first_128_siblings_wait_for_a_poll_boundary() {
    let core = pool(4);
    submit(&core, 128);
    assert_eq!(core.metrics().batches, 0);
    submit(&core, 1);
    assert_eq!(core.metrics().batches, 1);
    submit(&core, 63);
    assert_eq!(core.metrics().batches, 2);
    submit(&core, 64);
    assert_eq!(core.metrics().batches, 3);
    for lane in &core.lanes {
        assert_eq!(lock(&lane.queue).depth(), 64);
    }
    core.close();
}

#[test]
fn a_helper_can_only_drain_its_own_original_prefix() {
    let core = pool(2);
    submit(&core, 32);
    let start = Instant::now();
    {
        let mut src = lock(&core.lanes[0].queue);
        core.after_poll(&mut src, 0);
        core.share(&mut src, 0, start);
    }
    // Appending more nested work displaces the original hot task into
    // the FIFO but must not add it or any new tasks to the offered prefix.
    submit(&core, 8);
    let mut closed = Vec::new();
    {
        let mut src = lock(&core.lanes[0].queue);
        let mut dst = lock(&core.lanes[1].queue);
        let invitation = dst.burst.invitation.unwrap();
        assert_eq!(src.burst.remaining, 29);
        closed.extend(dst.fifo.drain(..));
        let stale = Invitation {
            generation: invitation.generation.wrapping_sub(1),
            ..invitation
        };
        src.refill(&mut dst, stale, start);
        src.refill(&mut dst, invitation, start + 2 * HISTORY);
        assert_eq!(dst.depth(), 0);
        // The source runs one hot and one FIFO task. Only the latter
        // consumes a slot in the helper's offer.
        closed.push(src.pop().unwrap());
        closed.push(src.pop().unwrap());
        assert_eq!(src.burst.remaining, 28);
        for _ in 0..14 {
            src.refill(&mut dst, invitation, start + HISTORY / 2);
            assert_eq!(dst.depth(), PAIR);
            assert_eq!(src.last_move, Some(start));
            closed.extend(dst.fifo.drain(..));
        }
        src.refill(&mut dst, invitation, start + HISTORY / 2);
        assert_eq!((src.depth(), dst.depth()), (8, 0));
    }
    for entry in closed {
        entry.task.close();
    }
    core.close();
    assert_eq!(core.metrics().live, 0);
}

#[test]
fn only_a_lone_new_external_root_can_share_during_a_receiver_lease() {
    use std::future::poll_fn;
    use std::task::Poll;

    #[derive(Debug, Clone, Copy, PartialEq)]
    enum Arrival {
        Fresh,
        OlderSibling,
        Woken,
        Migrated,
    }

    for arrival in [
        Arrival::Fresh,
        Arrival::OlderSibling,
        Arrival::Woken,
        Arrival::Migrated,
    ] {
        let core = pool(3);
        let lane = &core.lanes[0];
        let now = Instant::now();
        {
            let mut q = lock(&lane.queue);
            q.received = true;
            q.last_move = Some(now);
        }
        let saved = Arc::new(std::sync::Mutex::new(None));
        let waiter = saved.clone();
        let root = poll_fn(move |cx| {
            *lock(&waiter) = Some(cx.waker().clone());
            Poll::<()>::Pending
        });
        if arrival == Arrival::Migrated {
            assert!(core.submit(Some(1), root).is_ok());
            let mut src = lock(&core.lanes[1].queue);
            let mut dst = lock(&lane.queue);
            Balancer::send(&mut src, lane, &mut dst, Reason::Stall, 1, now);
        } else {
            if arrival == Arrival::OlderSibling {
                assert!(lane.inject(async {}, &core.stopping).is_ok());
            }
            assert!(lane.inject(root, &core.stopping).is_ok());
        }
        let mut task = lane.next(0, &core, None).unwrap();
        if arrival == Arrival::OlderSibling || arrival == Arrival::Woken {
            assert!(task.run(0).is_none());
            if arrival == Arrival::Woken {
                lock(&saved).take().unwrap().wake();
            }
            task = lane.next(0, &core, None).unwrap();
        }
        submit(&core, 32);
        {
            let mut src = lock(&lane.queue);
            core.after_poll(&mut src, 0);
            assert!(src.burst.sample.is_some(), "{arrival:?}");
            core.share(&mut src, 0, now);
            assert_eq!(src.burst.shared, arrival == Arrival::Fresh, "{arrival:?}");
            if arrival != Arrival::Fresh {
                // Changing only the observed time allows ordinary sharing.
                core.share(&mut src, 0, now + core.config.cooldown);
                assert!(src.burst.shared, "{arrival:?}");
            }
        }
        task.close();
        core.close();
        assert_eq!(core.metrics().live, 0);
    }
}
