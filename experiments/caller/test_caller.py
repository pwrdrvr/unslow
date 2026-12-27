import unittest
import csv
from collections import Counter
from pathlib import Path

import observe
import variants
import run


class Checks(unittest.TestCase):
    def test_three_program_comparison_requires_all_orders(self):
        for study in ("early", "wakes"):
            folder = Path(__file__).parent / study
            with (folder / "processes.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            with (folder / "medians.csv").open() as stream:
                table = list(csv.reader(stream))[1:]
            self.assertEqual(len(table), 32)
            self.assertEqual(table, [list(map(str, cells)) for cells in variants.report(rows)])
            self.assertEqual(len(rows), 144)
            for corrupt in (rows[:-1], rows + [rows[0]], list(reversed(rows))):
                with self.assertRaises(ValueError):
                    list(variants.report(corrupt))

    def test_positions_and_predecessors(self):
        for size in (5, 6):
            orders = run.orders(size)
            pairs = Counter((a, b) for row in orders for a, b in zip(row, row[1:]))
            self.assertEqual(len(pairs), size * (size - 1))
            self.assertEqual(set(pairs.values()), {len(orders) // size})
            for column in zip(*orders):
                self.assertEqual(set(Counter(column).values()), {len(orders) // size})
                self.assertEqual(set(column), set(range(size)))
        self.assertEqual(len(list(run.plan("placement"))), 400)
        self.assertEqual(len(list(run.plan("interval"))), 72)

    def test_trace(self):
        result = observe.counts([
            'epoll_wait(3<anon_inode:[eventpoll]>, [{events=EPOLLIN, data={u32=0, u64=0}}], 1024, 0) = 1',
            'epoll_wait(3, [], 1024, -1) = -1 EINTR (Interrupted system call)',
            'epoll_pwait2(3, [], 1024, NULL, NULL, 8) = 0',
            'write(4<anon_inode:[eventfd]>, "...", 8) = 8',
            'write(2, "eventfd", 7) = 7',
            'futex(0x1234, FUTEX_WAKE_PRIVATE, 1) = 1',
            'futex(0x1234, FUTEX_WAIT_BITSET_PRIVATE, 2, NULL, FUTEX_BITSET_MATCH_ANY) = 0',
        ])
        self.assertEqual(result, dict(epoll=3, epoll_zero=1, epoll_alt=1,
                                      futex=2, futex_wake=1, eventfd_write=1))

    def test_wrong_arm_count_or_work(self):
        case = next(c for c in run.plan("placement") if c["engine"] == "unslow-ct"
                    and c["clients"] == "32")
        row = dict(case, case="echo", workers="0", owners="1", budget="1", width="1",
                   rounds="32", jobs="16384", checksum="13639409967433822518",
                   moves="0", batches="0", handoffs="0", spawns="64", polls="192",
                   cross_edges="0", resume_changes="0", wall_ns="1000000000", user_us="500000",
                   sys_us="500000", cpu_ns_job="61035.15625", jobs_sec="16384", cores="1",
                   p50_ns="1", p95_ns="2", p99_ns="3", p999_ns="4", max_ns="5",
                   switches="3", voluntary="1", involuntary="2")
        run.validate(row, case)
        for key, value in dict(workers="1", owners="0", spawns="32", engine="unslow1",
                               rounds="128", checksum="0", interval="1", sys_us="0",
                               moves="1", p99_ns="9", polls="63").items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                run.validate({**row, key: value}, case)
