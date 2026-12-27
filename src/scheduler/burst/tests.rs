use super::*;
use crate::runtime::Config;
use std::sync::Arc;

// Drive real admission and transfer paths without starting any threads.
// The test represents the producer's first poll on lane zero.
fn pool(owners: usize) -> Arc<Core> {
    let config = Config {
        threads: Default::default(),
        inbox_interval: 16,
        workers: owners,
        owners,
        cpu_budget: owners,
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
fn one_block_per_participant_bounds_the_wait_for_a_producer() {
    for owners in [2, 4, 8, 10] {
        let core = pool(owners);
        let helpers = (owners - 1).min(MAX_HELPERS);
        let bound = (helpers + 1) * BLOCK;
        submit(&core, bound);
        assert_eq!(core.metrics().batches, 0);
        submit(&core, 1);
        assert_eq!(core.metrics().batches, helpers as u64);
        assert_eq!(lock(&core.lanes[0].queue).depth(), BLOCK + 1);
        let sizes: Vec<_> = core.lanes[1..]
            .iter()
            .map(|lane| lock(&lane.queue).depth())
            .collect();
        assert_eq!(sizes.iter().filter(|&&n| n == BLOCK).count(), helpers);
        assert_eq!(sizes.iter().sum::<usize>(), helpers * BLOCK);
        core.close();
    }
}

#[test]
fn the_second_sample_distinguishes_a_cheap_start_from_a_cheap_group() {
    // Drive the same clock explicitly to exercise both service boundaries.
    for (us, expected, batches) in [
        (1, Service::Cheap, 0),
        (2, Service::Ordinary, 1),
        (15, Service::Ordinary, 1),
        (16, Service::Costly, 3),
    ] {
        let core = pool(4);
        submit(&core, 129);
        let mut polled = Vec::new();
        {
            let mut src = lock(&core.lanes[0].queue);
            core.after_poll(&mut src, 0);
            let start = src.burst.sample.as_ref().unwrap().start;
            for elapsed in [Duration::from_nanos(500), Duration::from_micros(us)] {
                for _ in 0..2 {
                    polled.push(src.pop().unwrap());
                    src.stats.polls += 1;
                }
                assert_eq!(src.stats.polls, src.burst.check_turn);
                assert_eq!(src.stats.batches, 0);
                let sample = src.burst.sample.take().unwrap();
                core.finish_sample(&mut src, 0, sample, start + elapsed);
            }
            assert_eq!(src.stats.batches, batches);
            assert_eq!(src.burst.previous.as_ref().unwrap().service, expected);
            assert!(src.burst.sample.is_none());
        }
        for item in polled {
            item.task.close();
        }
        core.close();
        assert_eq!(core.metrics().live, 0);
    }
}

#[test]
fn a_busy_idle_index_allows_one_recheck_after_two_more_turns() {
    for miss_twice in [false, true] {
        let core = pool(3);
        submit(&core, 32);
        let mut polled = Vec::new();
        {
            let mut src = lock(&core.lanes[0].queue);
            core.after_poll(&mut src, 0);
            for attempt in 0..2 {
                for _ in 0..2 {
                    polled.push(src.pop().unwrap());
                    src.stats.polls += 1;
                }
                assert_eq!(src.stats.polls, src.burst.check_turn);
                let sample = src.burst.sample.take().unwrap();
                let now = sample.start + COSTLY * (attempt + 1);
                let _busy = (attempt == 0 || miss_twice).then(|| lock(&core.watch.idle));
                core.finish_sample(&mut src, 0, sample, now);
                assert_eq!(src.burst.sample.is_some(), attempt == 0);
            }
            assert_eq!(src.stats.batches, if miss_twice { 0 } else { 2 });
        }
        for item in polled {
            item.task.close();
        }
        core.close();
    }
}

#[test]
fn a_busy_producer_keeps_the_block_estimate_from_a_previous_wide_group() {
    let core = pool(4);
    lock(&core.lanes[0].queue).wide.peak = 512;
    submit(&core, 512);
    assert_eq!(core.metrics().batches, 3);
    for lane in &core.lanes {
        assert_eq!(lock(&lane.queue).depth(), 128);
    }
    core.close();
}

#[test]
fn mixed_arrivals_cannot_join_a_fresh_offer() {
    let core = pool(4);
    submit(&core, 40);
    let lane = &core.lanes[0];
    assert!(lane.inject(async {}, &core.stopping).is_ok());
    {
        let mut src = lock(&lane.queue);
        lane.receive(&mut src, false);
        core.after_poll(&mut src, 0);
        assert!(src.burst.sample.is_none());
        assert!(!src.burst.shared);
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
        OlderQueued,
        OlderSibling,
        Woken,
        Migrated,
    }

    for (coordinator, arrival) in [false, true].into_iter().flat_map(|coordinator| {
        [
            Arrival::Fresh,
            Arrival::OlderQueued,
            Arrival::OlderSibling,
            Arrival::Woken,
            Arrival::Migrated,
        ]
        .map(move |arrival| (coordinator, arrival))
    }) {
        let core = pool(3);
        let lane = &core.lanes[0];
        let now = Instant::now();
        {
            let mut q = lock(&lane.queue);
            q.received = true;
            q.last_move = Some(now);
            q.driver_polling = false;
            // next() also checks the inbox on this turn with an older
            // task present. Exercise both ways of appending to that FIFO.
            q.stats.polls = 16;
        }
        let saved = Arc::new(std::sync::Mutex::new(None));
        let waiter = saved.clone();
        let root = poll_fn(move |cx| {
            *lock(&waiter) = Some(cx.waker().clone());
            Poll::<()>::Pending
        });
        if arrival == Arrival::Migrated {
            // Even a root originally tagged as isolated loses eligibility
            // when another worker takes it before its first poll.
            let other = &core.lanes[1];
            assert!(other.inject(root, &core.stopping).is_ok());
            let mut src = lock(&other.queue);
            src.received = true;
            other.receive(&mut src, false);
            assert!(src.fifo.front().unwrap().isolated_root);
            let mut dst = lock(&lane.queue);
            Balancer::send(&mut src, lane, &mut dst, Reason::Stall, 1, now);
        } else {
            if matches!(arrival, Arrival::OlderQueued | Arrival::OlderSibling) {
                assert!(lane.inject(async {}, &core.stopping).is_ok());
            }
            if arrival == Arrival::OlderQueued {
                lane.receive(&mut lock(&lane.queue), false);
            }
            assert!(lane.inject(root, &core.stopping).is_ok());
        }
        if coordinator {
            Balancer::new(core.lanes.len()).check(&core, now);
            assert!(!lane.pending.load(Acquire));
        }
        let mut task = lane.next(0, &core, None).unwrap();
        if matches!(
            arrival,
            Arrival::OlderQueued | Arrival::OlderSibling | Arrival::Woken
        ) {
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
            assert_eq!(
                src.burst.shared,
                arrival == Arrival::Fresh,
                "coordinator={coordinator}, {arrival:?}"
            );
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

#[test]
fn a_hot_wake_cannot_take_a_queued_roots_first_turn() {
    let core = pool(2);
    let lane = &core.lanes[0];
    let saved = Arc::new(std::sync::Mutex::new(None));
    let waiter = saved.clone();
    let task = std::future::poll_fn(move |cx| {
        *lock(&waiter) = Some(cx.waker().clone());
        std::task::Poll::<()>::Pending
    });
    assert!(lane.inject(task, &core.stopping).is_ok());
    assert!(lane.next(0, &core, None).unwrap().run(0).is_none());
    let now = Instant::now();
    {
        let mut q = lock(&lane.queue);
        q.driver_polling = false;
        q.received = true;
        q.last_move = Some(now);
    }
    assert!(lane.inject(async {}, &core.stopping).is_ok());
    Balancer::new(2).check(&core, now);
    assert!(!lane.pending.load(Acquire));
    lock(&saved).take().unwrap().wake();
    let woken = lane.next(0, &core, None).unwrap();
    {
        let q = lock(&lane.queue);
        assert_ne!(q.burst.external_turn, Some(q.stats.polls));
        assert!(q.fifo.front().unwrap().isolated_root);
    }
    woken.close();
    let root = lane.next(0, &core, None).unwrap();
    {
        let q = lock(&lane.queue);
        assert_eq!(q.burst.external_turn, Some(q.stats.polls));
    }
    root.close();
    core.close();
    assert_eq!(core.metrics().live, 0);
}

#[test]
fn newer_arrivals_cannot_extend_an_ordinary_block_transfer() {
    let core = pool(4);
    submit(&core, 128);
    {
        let mut src = lock(&core.lanes[0].queue);
        core.after_poll(&mut src, 0);
    }
    // The producer has returned. Appending 128 more tasks cannot turn
    // its original 127 FIFO entries into three transferable blocks.
    let lane = &core.lanes[0];
    for _ in 0..128 {
        assert!(lane.inject(async {}, &core.stopping).is_ok());
    }
    {
        let mut src = lock(&lane.queue);
        lane.receive(&mut src, false);
        src.stats.polls += 4;
        let sample = src.burst.sample.take().unwrap();
        let now = sample.start + CHEAP;
        core.finish_sample(&mut src, 0, sample, now);
        assert_eq!(src.stats.batches, 1);
        assert_eq!(src.depth(), 192);
    }
    core.close();
}

#[test]
fn an_extra_cheap_item_does_not_force_a_full_split() {
    for limit in [128, 256, 512] {
        for excess in [0, 1, 32, 64, limit - BLOCK, limit, 4096] {
            let previous = Previous {
                width: limit + excess,
                at: Instant::now(),
                service: Service::Cheap,
            };
            let reserve = previous.cheap_reserve(limit);
            assert_eq!(limit - reserve, excess.min(limit - BLOCK));
            assert!(reserve >= BLOCK);
        }
    }
}

#[test]
fn a_wide_producer_can_update_the_next_estimate_without_a_second_offer() {
    let core = pool(4);
    submit(&core, 257);
    {
        let mut src = lock(&core.lanes[0].queue);
        assert_eq!(src.stats.batches, 3);
        assert_eq!(src.burst.check_turn, src.stats.polls);
        core.after_poll(&mut src, 0);
        assert!(src.burst.shared);
        assert_eq!(src.burst.remaining, 0);
        let sample = src.burst.sample.take().unwrap();
        assert_eq!(sample.width, 257);
        let now = sample.start + COSTLY;
        src.stats.polls += 2;
        core.finish_sample(&mut src, 0, sample, now);
        assert_eq!(src.stats.batches, 3);
        assert_eq!(
            src.burst.previous.as_ref().unwrap().service,
            Service::Costly
        );
    }
    core.close();
}
