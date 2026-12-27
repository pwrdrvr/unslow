"""Offline tests for results, timeouts and closing the inventory."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import audit


class Accounting(unittest.TestCase):
    def test_empty_ok_and_ignored_are_different(self):
        data = ("test one ... ok\n"
                "test two - should panic ... ok\n"
                "test three ... ignored, requires another OS\n"
                "test result: ok. 2 passed; 0 failed; 1 ignored; 0 measured\n")
        self.assertEqual(audit.results(["one", "two", "three"], data, 0),
                         {"one": "ok", "two": "ok", "three": "ignored"})
        self.assertEqual(audit.results([], "test result: ok. 0 passed; 0 failed; 0 ignored;\n", 0), {})

    def test_reject_unknown_duplicate_and_silent_success(self):
        for stdout in ("test wrong ... ok\n", "test x ... ok\ntest x ... ok\n",
                       "test x ... ok\n", "test result: ok. 1 passed; 0 failed; 0 ignored;\n",
                       "test x ... FAILED\ntest result: FAILED. 0 passed; 1 failed; 0 ignored;\n"):
            with self.subTest(stdout=stdout), self.assertRaises(ValueError):
                audit.results(["x"], stdout, 0)

    def test_timeout_is_not_a_pass_or_an_abort(self):
        for code, result in (("timeout", "timeout"), (-6, "aborted")):
            self.assertEqual(audit.results(["x", "y", "z"],
                                           "test x ... ok\ntest y ... ", code),
                             {"x": "ok", "y": result, "z": "unrun"})

    def test_resume_only_the_unstarted_cases(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(audit, "call") as invoke:
            folder = Path(temp)
            invoke.side_effect = [
                (0, "a: test\nb: test\nc: test\nd: test\n", 0.01),
                ("timeout", "test a ... ok\ntest b ... ", 3.0),
                (-6, "test c ... ", 0.1),
                (0, "test d ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored;\n", 0.1),
            ]
            outcome = audit.exercise(folder, folder, "owner-tests", "example", "bin", 3)
            self.assertEqual(outcome["cases"], {"a": "ok", "b": "timeout", "c": "aborted", "d": "ok"})
            self.assertEqual(outcome["status"], "timeout")
            self.assertEqual(invoke.call_args_list[2].args[0][-3:], ["--exact", "c", "d"])
            self.assertEqual(invoke.call_args_list[3].args[0][-2:], ["--exact", "d"])
            self.assertEqual(len(list(folder.glob("*.log"))), 3)
            self.assertEqual(len(outcome["attempts"]), 3)

    def test_build_log_must_account_for_every_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rows = []
            for pkg in ("stock-tests", "stock-apps"):
                (root / pkg).mkdir()
                manifest = root / pkg / "Cargo.toml"
                manifest.write_text('[[test]]\nname="same_name"\n')
                rows.append(json.dumps(dict(
                    manifest_path=str(manifest), target=dict(kind=["test"],name="same_name"),
                    reason="compiler-message",message=dict(level="error",message="example error")
                )))
            path = root / "build.jsonl"
            path.write_text(rows[0])
            with self.assertRaises(ValueError):
                list(audit.artifacts(root, path, "stock"))
            path.write_text("\n".join(rows))
            self.assertEqual(len(list(audit.artifacts(root, path, "stock"))), 2)


if __name__ == "__main__":
    unittest.main()
