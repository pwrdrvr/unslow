// Adapted from ci/scheduler/src/cases.rs. See SOURCES.md and licenses/.
//! Scheduler workloads additional to the original M2 matrix.
use rayon::prelude::*;
use std::hint::black_box;

pub fn small(jobs: usize, fifo: bool) {
    for i in 0..128 {
        if fifo {
            rayon::scope_fifo(|s| {
                for j in 0..jobs {
                    s.spawn_fifo(move |_| {
                        black_box((i, j));
                    });
                }
            });
        } else {
            rayon::scope(|s| {
                for j in 0..jobs {
                    s.spawn(move |_| {
                        black_box((i, j));
                    });
                }
            });
        }
    }
}

fn chain(s: &rayon::Scope<'_>, n: usize) {
    if n > 0 {
        s.spawn(move |s| chain(s, n - 1));
    }
}

pub fn run(case: &str) -> u64 {
    match case {
        "empty" => small(0, false),
        "one" => small(1, false),
        "four" => small(4, false),
        "sixteen" => small(16, false),
        "fifo4" => small(4, true),
        "fifo16" => small(16, true),
        "scan-eager" | "scan-cap" | "recursive-medium" => {
            use std::sync::atomic::AtomicUsize;
            let active = AtomicUsize::new(1);
            let cap = (case == "scan-cap").then_some((&active, rayon::current_num_threads() * 4));
            rayon::scope(|s| visit(s, 1, 8192, case != "recursive-medium", cap));
            assert_eq!(active.into_inner(), 1);
        }
        "chain" => rayon::scope(|s| chain(s, 2048)),
        "nested" => rayon::scope(|s| {
            for _ in 0..64 {
                s.spawn(|_| {
                    rayon::scope(|inner| {
                        for i in 0..16 {
                            inner.spawn(move |_| {
                                black_box(super::mix(i, 24));
                            });
                        }
                    })
                });
            }
        }),
        "reopen" => rayon::scope(|s| {
            s.spawn_broadcast(|s, ctx| {
                for i in 0..128 {
                    let id = ctx.index() * 128 + i;
                    s.spawn(move |_| {
                        black_box(super::mix(id as u64, 16));
                    });
                    rayon::yield_local();
                }
            });
        }),
        "fifo-tree" => rayon::scope_fifo(|s| {
            for i in 0..128 {
                s.spawn_fifo(move |s| {
                    for j in 0..32 {
                        s.spawn_fifo(move |_| {
                            black_box(super::mix(i * 32 + j, 24));
                        });
                    }
                });
            }
        }),
        "mixed" => rayon::scope(|s| {
            for i in 0..64 {
                s.spawn(move |s| {
                    rayon::join(
                        || {
                            black_box(super::fork(i, 6, 32));
                        },
                        || {
                            s.spawn(move |_| {
                                black_box(super::mix(i, 512));
                            });
                        },
                    );
                });
            }
        }),
        "heavy-tail" | "striped" => {
            return (0..131072usize)
                .into_par_iter()
                .map(|i| {
                    let heavy = if case == "heavy-tail" {
                        i >= 129024
                    } else {
                        i % 64 == 0
                    };
                    super::mix(i as u64, if heavy { 3088 } else { 16 })
                })
                .reduce(|| 0, |a, b| a ^ b);
        }
        _ => panic!("unknown scheduler case: {case}"),
    }
    0
}

// Model a scan where the expensive nodes are scattered throughout a four-way
// tree. All policies visit the same IDs. Only the capped policy pays for the
// admission counter, just as in the application-level workaround.
fn visit<'a>(
    s: &rayon::Scope<'a>,
    id: usize,
    count: usize,
    mixed: bool,
    cap: Option<(&'a std::sync::atomic::AtomicUsize, usize)>,
) {
    use std::sync::atomic::Ordering::Relaxed;
    let steps = if !mixed {
        512
    } else if id % 32 == 0 {
        8192
    } else {
        24
    };
    black_box(super::mix(id as u64, steps));
    let width = (count - 1).div_ceil(4).max(1);
    for offset in (1..count).step_by(width) {
        let len = width.min(count - offset);
        if let Some((active, limit)) = cap {
            if active
                .fetch_update(Relaxed, Relaxed, |n| (n < limit).then_some(n + 1))
                .is_err()
            {
                visit(s, id + offset, len, mixed, cap);
                continue;
            }
        }
        s.spawn(move |s| {
            visit(s, id + offset, len, mixed, cap);
            if let Some((active, _)) = cap {
                active.fetch_sub(1, Relaxed);
            }
        });
    }
}
