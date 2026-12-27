//! Postprocessing only, after stopping the workload clocks.
use super::{Job, Settings};
use std::io::{BufWriter, Write};
use std::time::Instant;

#[derive(Clone, Copy)]
pub(super) struct Marks {
    pub start: Instant,
    pub entered: Instant,
    pub done: Instant,
    pub observed: Instant,
    pub from: usize,
    pub on: usize,
    pub resumed: usize,
}

impl Marks {
    fn row(&self, previous: Instant, starts: &[Instant]) -> [u64; 7] {
        let start_rank = |at| starts.partition_point(|&t| t < at);
        let ahead = start_rank(self.entered) - start_rank(self.start);
        let behind = start_rank(self.observed) - start_rank(self.done);
        let ns = |a: Instant, b: Instant| a.duration_since(b).as_nanos() as u64;
        assert!(
            self.start <= self.entered && self.entered <= self.done && self.done <= self.observed
        );
        assert!(previous <= self.observed);
        [
            ns(self.entered, self.start),
            ns(self.done, self.start),
            ns(self.observed, self.start),
            ns(self.observed, self.done),
            ns(previous.max(self.done), self.done),
            ahead as u64,
            behind as u64,
        ]
    }
}

pub(super) fn summarize(batches: &[Vec<Job>], s: Settings, start: Instant, spills: u64) {
    let mut starts: Vec<_> = batches
        .iter()
        .flatten()
        .map(|job| job.marks.unwrap().entered)
        .collect();
    assert_eq!(starts.len(), s.jobs);
    starts.sort_unstable();
    let mut rows = Vec::with_capacity(starts.len());
    let mut crossed = 0usize;
    for (id, batch) in batches.iter().enumerate() {
        let mut previous = start;
        for (ordinal, job) in batch.iter().enumerate() {
            let marks = job.marks.unwrap();
            if ordinal % s.width == 0 {
                previous = start;
            }
            let row = marks.row(previous, &starts);
            assert!(row[2] <= job.latency_ns);
            previous = previous.max(marks.done);
            crossed += usize::from(marks.from != marks.on || marks.on != marks.resumed);
            rows.push((id, ordinal, row, marks));
        }
    }
    let mut summary = format!("overflows,crossed\n{spills},{crossed}");
    let mut values = Vec::with_capacity(s.jobs);
    let mut header = String::new();
    let mut body = String::new();
    let labels = [
        "start", "finish", "seen", "lag", "earlier", "ahead", "behind",
    ];
    for (i, label) in labels.iter().enumerate() {
        values.clear();
        values.extend(rows.iter().map(|r| r.2[i]));
        values.sort_unstable();
        for (key, p) in [("50", 500), ("99", 990), ("999", 999), ("max", 1000)] {
            let k = (p * values.len()).div_ceil(1000) - 1;
            header.push_str(&format!(",{label}_{key}"));
            body.push_str(&format!(",{}", values[k]));
        }
    }
    rows.sort_unstable_by_key(|r| (std::cmp::Reverse(r.2[2]), r.0, r.1));
    let count = s.jobs.div_ceil(1000);
    let tail = &rows[..count];
    let slow_finish = tail.iter().filter(|r| r.2[1] * 2 >= r.2[2]).count();
    let held = tail.iter().filter(|r| r.2[4] * 2 > r.2[2]).count();
    let other = count - slow_finish - held;
    header.push_str(",tail_n,finish_half,earlier_half,other");
    body.push_str(&format!(",{count},{slow_finish},{held},{other}"));
    let split = summary.find('\n').unwrap();
    summary.insert_str(split, &header);
    summary.push_str(&body);
    println!("{summary}");
    if let Some(path) = std::env::var_os("FANOUT_TRACE") {
        let mut file = BufWriter::new(std::fs::File::create_new(path).unwrap());
        writeln!(file, "client,wave,slot,issued_ns,entered_ns,finished_ns,observed_ns,earlier_ns,starts_ahead,starts_behind,from,on,resumed").unwrap();
        let limit = if std::env::var_os("FANOUT_ALL").is_some() {
            rows.len()
        } else {
            count
        };
        for &(id, ordinal, metrics, m) in &rows[..limit] {
            let ns = |t: Instant| t.duration_since(start).as_nanos();
            writeln!(
                file,
                "{id},{},{},{},{},{},{},{},{},{},{},{},{}",
                ordinal / s.width,
                ordinal % s.width,
                ns(m.start),
                ns(m.entered),
                ns(m.done),
                ns(m.observed),
                metrics[4],
                metrics[5],
                metrics[6],
                m.from,
                m.on,
                m.resumed
            )
            .unwrap();
        }
        file.flush().unwrap();
    }
}
