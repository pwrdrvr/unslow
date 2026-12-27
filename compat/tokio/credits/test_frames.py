from pathlib import Path
from unittest import TestCase

from frames import check_runs, predicted, stops


class CooperativeBudget(TestCase):
    def test_unchanged_channel_and_timer_cases(self):
        self.assertEqual(check_runs(Path(__file__).parent / "raw"),
                         {"frames": 192, "refresh": 384, "renew": 384})

    def test_stopping_points(self):
        a, b = stops(128, rounds=32), stops(127, rounds=32)
        self.assertEqual(a, dict.fromkeys(range(3, 32, 2), 0))
        self.assertEqual(b, dict(zip(range(2, 33, 2), range(63, 47, -1), strict=True)))
        self.assertTrue(stops(128).keys().isdisjoint(stops(127)))
        self.assertEqual(predicted("frames", "base"), 18000)
        self.assertEqual(predicted("frames", "driver"), 19128)

    def test_full_budget_and_next_receive(self):
        self.assertEqual(stops(128, rounds=2), {})
        self.assertEqual(stops(128, rounds=3), {3: 0})
        self.assertEqual(stops(127, rounds=2), {2: 63})
        self.assertEqual(stops(127, messages=0), {})

    def test_controls_either_side_of_64(self):
        for messages in (63, 65):
            self.assertEqual(len(stops(128, messages=messages)),
                             len(stops(127, messages=messages)))
