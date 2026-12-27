//! Measure the tickets with scheduling transfers out of the way. Parent
//! polls never wait for a worker before finishing their submissions.
use std::future::poll_fn;
use std::sync::mpsc;
use std::task::Poll;
use std::time::Duration;
use unslow::{Builder, Runtime, spawn, worker_id};

fn pool(batch: Option<bool>, threshold: usize) -> Runtime {
    let mut b = Builder::new_multi_thread();
    b.worker_threads(4)
        .overload_threshold(threshold)
        .check_interval(Duration::from_secs(30));
    if let Some(enabled) = batch {
        b.block_on_batching(enabled);
    }
    b.build().unwrap()
}

async fn turns(sizes: &[usize]) -> Vec<usize> {
    let mut tasks = Vec::new();
    for &count in sizes {
        for _ in 0..count {
            tasks.push(spawn(async { worker_id().unwrap() }));
        }
        let mut first = true;
        poll_fn(|cx| {
            if std::mem::take(&mut first) {
                cx.waker().wake_by_ref();
                Poll::Pending
            } else {
                Poll::Ready(())
            }
        })
        .await;
    }
    let mut ids = Vec::new();
    for task in tasks {
        ids.push(task.await.unwrap());
    }
    ids
}

#[test]
fn previous_poll_hint_and_empty_poll_work_with_both_entry_points() {
    let sizes = [8, 4, 0, 4];
    for handle in [false, true] {
        for setup in [None, Some(true), Some(false)] {
            let rt = pool(setup, 4);
            let tickets = if handle {
                rt.handle().block_on(turns(&sizes))
            } else {
                rt.block_on(turns(&sizes))
            };
            if setup == Some(false) {
                assert_eq!(tickets, [0, 1, 2, 3].repeat(4));
            } else {
                assert_eq!(tickets, [0, 1, 2, 3, 0, 0, 0, 0, 1, 1, 1, 1, 2, 3, 0, 1]);
            }
            assert_eq!(rt.metrics().moves(), 0);
        }
    }
}

#[test]
fn a_lower_split_threshold_need_not_group_the_remaining_spawns() {
    let rt = pool(None, 16);
    let ids = rt.block_on(turns(&[24]));
    assert_eq!(&ids[..16], &[0, 1, 2, 3].repeat(4));
    assert_eq!(&ids[16..], &[0; 8]);
    let rt = pool(Some(false), 16);
    assert_eq!(rt.block_on(turns(&[24])), [0, 1, 2, 3].repeat(6));
}

#[test]
fn a_busy_caller_publishes_immediately_and_nested_spawns_stay_local() {
    for setup in [true, false] {
        let rt = pool(Some(setup), 4);
        let (post, got) = mpsc::channel();
        rt.block_on(async move {
            let mut joins = Vec::new();
            for _ in 0..12 {
                let tx = post.clone();
                joins.push(spawn(async move {
                    let parent = worker_id().unwrap();
                    let child = spawn(async { worker_id().unwrap() });
                    tx.send((parent, child.await.unwrap())).unwrap();
                }));
            }
            drop(post);
            // Stay inside this poll. No batched spawn may depend on a flush.
            for _ in 0..12 {
                let (parent, child) = got.recv_timeout(Duration::from_secs(3)).unwrap();
                assert_eq!(parent, child);
            }
            for join in joins {
                join.await.unwrap();
            }
        });
    }
}
