"""Behavioral checks for the Rust split and the tracked-file scan."""

import tempfile
import unittest
from pathlib import Path

from count_loc import analyze, bucket, default_binary, git
from rust_tests import split_rust


class AccountingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, files):
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    def test_mixed_rust(self):
        source = r"""
// #[cfg(test)] mod pretend {}
const TEXT: &str = r#"#[test] }"#;
#[cfg(any(test, feature = "rt"))]
fn shared() {}
#[cfg(not(all(test, loom)))]
fn regular() {}
#[cfg(feature = "test-util")]
fn available() {}
#[allow(dead_code)]
#[cfg(all(
    feature = "rt",
    test,
))]
mod cases {
    /* } /* } */ */
    #[test]
    fn nested() { println!("}"); }
}
#[tokio::test(flavor = "current_thread")]
async fn lone() {}
impl Thing {
    #[cfg(test)]
    fn helper() {}
    fn stays() {}
}
cfg_rt! {
    #[cfg(any(test, fuzzing))]
    mod checks {}
    fn wrapped() {}
}
mod internal { #![cfg(test)] fn unit() {} }
#[cfg(any())]
fn inactive() {}
fn after() {}
"""
        self.write({"src/lib.rs": source})
        tests, masked, warnings = split_rust(self.root, {"src/lib.rs"}, set())
        self.assertEqual((tests, warnings), (set(), []))
        product = masked["src/lib.rs"].decode()
        for name in (
            "TEXT",
            "shared",
            "regular",
            "available",
            "stays",
            "wrapped",
            "inactive",
            "after",
        ):
            self.assertIn(name, product)
        for name in ("dead_code", "cases", "nested", "lone", "helper", "checks", "internal"):
            self.assertNotIn(name, product)

    def test_external_modules(self):
        files = {
            "src/lib.rs": """
                #[path = "suite/check.rs"]
                #[cfg(test)] mod harness;
                mod always;
                mod inner;
                mod normal;
            """,
            "src/suite/check.rs": 'mod child; #[path = "../always.rs"] mod other;',
            "src/suite/child.rs": "fn verify() {}",
            "src/inner.rs": "#![cfg(test)]\nmod helper;",
            "src/inner/helper.rs": "fn check() {}",
            "src/always.rs": "fn shared() {}",
            "src/normal.rs": "fn normal() {}",
        }
        self.write(files)
        tests, masked, warnings = split_rust(self.root, set(files), set())
        self.assertEqual(
            tests,
            {"src/suite/check.rs", "src/suite/child.rs", "src/inner.rs", "src/inner/helper.rs"},
        )
        self.assertEqual(masked["src/lib.rs"].split(), b"mod always; mod normal;".split())
        self.assertFalse(warnings)

    def test_peer_layouts(self):
        for repo, path, group in [
            ("rayon", "src/iter/interleave_shortest.rs", "product"),
            ("rayon", "rayon-core/build.rs", "product"),
            ("rayon", "src/compile_fail/mod.rs", "tests"),
            ("rayon", "rayon-demo/src/main.rs", "bench_and_probes"),
            ("tokio", "tokio-test/src/task.rs", "test_support"),
            ("tokio", "tokio/src/runtime/metrics/mock.rs", "product"),
            ("tokio", "tests-integration/src/lib.rs", "tests"),
            ("unslow", "experiments/http/src/main.rs", "bench_and_probes"),
            ("unslow", "compat/tokio/identity.rs", "compat"),
            ("unslow", "src/scheduler/balance_tests.rs", "tests"),
            ("unslow", "src/test_support.rs", "product"),
        ]:
            self.assertEqual(bucket(repo, path), group, path)

    def test_tracked_snapshot(self):
        # After masking the two product files are identical. Both must survive.
        files = {
            "src/lib.rs": "fn keep() {}\n#[test]\nfn first() {}\n",
            "src/other.rs": "fn keep() {}\n#[test]\nfn other() {}\n",
            "tests/a.rs": "#[test]\nfn duplicate() {}\n",
            "tests/b.rs": "#[test]\nfn duplicate() {}\n",
            "Cargo.lock": "version = 3\n",
        }
        self.write(files)
        (self.root / "src/link.rs").symlink_to("lib.rs")
        git(self.root, "init", "-q")
        git(self.root, "add", ".")
        git(
            self.root,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )
        self.write({"src/untracked.rs": "fn ignore() {}"})
        report = analyze(default_binary(), "unslow", self.root)
        self.assertEqual(report["raw"]["product"], 6)
        self.assertEqual(report["inline_tests"], 4)
        self.assertEqual(report["adjusted"]["product"], 2)
        self.assertEqual(report["adjusted"]["tests"], 6)
        self.assertEqual(report["total_sloc"], 8)
        self.assertEqual(report["rust_test_sloc"], 6)
        self.assertEqual(report["product_by_module"]["unslow"], {"lib": 1, "other": 1})
        self.assertEqual(set(report["excluded"]), {"Cargo.lock", "src/link.rs"})
        self.assertTrue(report["dirty"])
        self.assertEqual((self.root / "src/lib.rs").read_text(), files["src/lib.rs"])


if __name__ == "__main__":
    unittest.main()
