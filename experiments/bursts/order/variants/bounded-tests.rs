// A logical future sample keeps the history fresh across preemption in
// tests of real admission. The expiration boundary is tested separately.
fn repeated_group(owners: usize, width: usize) -> Arc<Core> {
    let core = pool(owners);
    lock(&core.lanes[0].queue).burst.previous = Some(Previous {
        at: Instant::now() + Duration::from_secs(60),
        width,
        service: Service::Ordinary,
    });
    core
}

fn ids(q: &Queue) -> Vec<std::num::NonZeroU64> {
    q.fifo.iter().chain(&q.hot).map(|x| x.task.id()).collect()
}

#[test]
fn measured_repeats_keep_the_first_siblings_in_original_order() {
    let core = repeated_group(4, 256);
    submit(&core, 127);
    let start = ids(&lock(&core.lanes[0].queue));
    submit(&core, 1);
    let initial = ids(&lock(&core.lanes[0].queue));
    assert_eq!(initial.len(), 64);
    assert_eq!(&initial[..63], &start[..63]);
    let mut first = None;
    for lane in &core.lanes[1..] {
        let dst = lock(&lane.queue);
        if dst.depth() != 0 {
            assert_eq!(ids(&dst), start[63..]);
            first = Some(lane.id);
        }
    }
    let first = first.unwrap();
    submit(&core, 128);
    assert_eq!(core.metrics().batches, 3);
    let mut all = std::collections::HashSet::new();
    for lane in &core.lanes {
        let q = lock(&lane.queue);
        assert_eq!(q.depth(), 64);
        let positions = ids(&q);
        if lane.id == 0 {
            assert_eq!(&positions[..63], &start[..63]);
        } else if lane.id == first {
            assert_eq!(positions, start[63..]);
        }
        assert!(positions.into_iter().all(|id| all.insert(id)));
    }
    assert_eq!(all.len(), 256);
    core.close();
    assert_eq!(core.metrics().live, 0);
}

#[test]
fn a_producer_outgrowing_the_measured_group_releases_the_oldest() {
    let core = repeated_group(4, 128);
    submit(&core, 128);
    let ids_held = ids(&lock(&core.lanes[0].queue));
    assert_eq!(ids_held.len(), 64);
    // No return, idle interval or new producer turn intervenes.
    submit(&core, 64);
    assert_eq!(core.metrics().batches, 2);
    let source = ids(&lock(&core.lanes[0].queue));
    assert!(source.iter().all(|id| !ids_held.contains(id)));
    assert_eq!(
        core.lanes[1..]
            .iter()
            .filter(|lane| { ids(&lock(&lane.queue)) == ids_held })
            .count(),
        1
    );
    core.close();
    assert_eq!(core.metrics().live, 0);
}

#[test]
fn finite_window_ignores_unqualified_service_and_mixed_arrivals() {
    let core = repeated_group(4, 256);
    submit(&core, 128);
    {
        let mut src = lock(&core.lanes[0].queue);
        let time = Instant::now();
        src.burst.previous.as_mut().unwrap().at = time;
        for stall in [Duration::from_micros(500), Duration::from_secs(1)] {
            let bound = time + stall.min(HISTORY);
            assert!(src.keep_prefix(bound - Duration::from_nanos(1), stall));
            assert!(!src.keep_prefix(bound, stall));
        }
        src.fifo_only = true;
        assert!(!src.keep_prefix(time, core.config.stall));
        src.fifo_only = false;
        for service in [Service::Cheap, Service::Costly] {
            src.burst.previous.as_mut().unwrap().service = service;
            assert!(!src.keep_prefix(time, core.config.stall));
        }
        src.burst.previous.as_mut().unwrap().service = Service::Ordinary;
        src.wide.peak += 1;
        assert!(!src.keep_prefix(time, core.config.stall));
        src.wide.peak -= 1;
        src.burst.invalidate();
        assert!(!src.keep_prefix(time, core.config.stall));
    }
    core.close();
    assert_eq!(core.metrics().live, 0);
}

#[test]
fn an_older_submission_cannot_be_held_for_a_new_group() {
    let core = repeated_group(4, 256);
    submit(&core, 64);
    let lane = &core.lanes[0];
    let oldest = ids(&lock(&lane.queue))[0];
    assert!(lane.inject(async {}, &core.stopping).is_ok());
    {
        let mut q = lock(&lane.queue);
        lane.receive(&mut q, false);
    }
    submit(&core, 63);
    assert_eq!(core.metrics().batches, 1);
    assert!(!ids(&lock(&lane.queue)).contains(&oldest));
    core.close();
    assert_eq!(core.metrics().live, 0);
}

#[test]
fn a_stalled_producer_can_release_the_whole_retained_prefix() {
    let core = repeated_group(4, 256);
    submit(&core, 128);
    let lane = &core.lanes[0];
    let held = ids(&lock(&lane.queue));
    let sent = lock(&lane.queue).last_move.unwrap();
    let mut balancer = Balancer::new(4);
    balancer.check(&core, sent);
    assert_eq!(lock(&lane.queue).depth(), 64);
    balancer.check(&core, sent + core.config.stall);
    assert_eq!(lock(&lane.queue).depth(), 0);
    let mut moved = Vec::new();
    for dest in &core.lanes[1..] {
        let q = lock(&dest.queue);
        for job in &q.fifo {
            if job.moved == Some(Reason::Stall) {
                moved.push(job.task.id());
            }
        }
    }
    assert_eq!(moved.len(), held.len());
    assert!(held.iter().all(|id| moved.contains(id)));
    core.close();
    assert_eq!(core.metrics().live, 0);
}
