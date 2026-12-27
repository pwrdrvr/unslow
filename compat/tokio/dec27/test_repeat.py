import unittest

import repeat


def cell(*, cpu="gain", wall="gain", tail="inside"):
    def result(direction):
        return dict(direction=direction, pairs="6", budget="5")
    return {("probes", "sample", 4): {"cpu_ns/op": result(cpu),
                                     "wall_ns/op": result(wall),
                                     "p99_ns": result(tail)}}


class Repeat(unittest.TestCase):
    def test_cpu_wall_do_not_erase_tail(self):
        [r] = repeat.compare(cell(), cell(tail="loss"))
        self.assertEqual((r["original"], r["repeat"]), ("Within", "Loss"))
        self.assertEqual((r["original_cpu_wall"], r["repeat_cpu_wall"]), (1, 1))
        self.assertEqual(r["repeat_losses"], "p99_ns")
        self.assertEqual(r["repeated_losses"], "")

    def test_open_is_separate(self):
        [r] = repeat.compare(cell(cpu="open"), cell(tail="gain"))
        self.assertEqual((r["original"], r["repeat"]), ("Open", "Gain"))
        self.assertEqual((r["original_cpu_wall"], r["repeat_cpu_wall"]), (0, 1))

    def test_loss_identity(self):
        [r] = repeat.compare(cell(cpu="loss", wall="loss"), cell(cpu="loss", tail="loss"))
        self.assertEqual((r["original"], r["repeat"]), ("Loss", "Loss"))
        self.assertEqual(r["repeated_losses"], "cpu_ns/op")

    def test_missing_or_different_inputs(self):
        for key, value in (("budget", "10"), ("pairs", "4")):
            b = cell()
            next(iter(b.values()))["p99_ns"][key] = value
            with self.assertRaises(ValueError):
                list(repeat.compare(cell(), b))
        with self.assertRaises(ValueError):
            list(repeat.compare(cell(), {}))
        b = cell()
        del next(iter(b.values()))["wall_ns/op"]
        with self.assertRaises(ValueError):
            list(repeat.compare(cell(), b))

    def test_missing_wall_for_idle_or_criterion(self):
        r = repeat.summary({"criterion_ns": dict(direction="gain")})
        self.assertEqual(r["result"], "Gain")
        self.assertIsNone(r["cpu_wall"])


if __name__ == "__main__":
    unittest.main()
