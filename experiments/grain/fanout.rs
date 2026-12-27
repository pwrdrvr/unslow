        Case::Fanout | Case::Inject => {
            assert_eq!(s.case, Case::Fanout);
            assert_eq!(s.clients, 1);
            let mut children = Vec::with_capacity(s.width.div_ceil(GROUP));
            let mut starts = Vec::with_capacity(s.width);
            for base in (0..s.jobs).step_by(s.width) {
                let end = s.jobs.min(base + s.width);
                let from = thread_id();
                for first in (base..end).step_by(GROUP) {
                    let len = GROUP.min(end - first);
                    // Each logical request is timestamped before submitting its group.
                    for _ in 0..len {
                        starts.push(Instant::now());
                    }
                    let child = tokio::spawn(async move {
                        let mut values = [0_u64; GROUP];
                        for (i, value) in values[..len].iter_mut().enumerate() {
                            *value = compute(first + i, s.rounds);
                        }
                        (values, thread_id())
                    });
                    children.push((len, child));
                }
                let mut previous = from;
                let mut issued = starts.drain(..);
                for (len, child) in children.drain(..) {
                    let (values, on) = child.await.unwrap();
                    for &value in &values[..len] {
                        let resumed = thread_id();
                        results.push(Job::new(
                            issued.next().unwrap(), value, u64::from(from != on),
                            u64::from(previous != resumed),
                        ));
                        previous = resumed;
                    }
                }
                assert!(issued.next().is_none());
            }
        }
