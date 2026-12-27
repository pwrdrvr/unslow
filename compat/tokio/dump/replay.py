"""Audit the saved Linux signal and trace diagnostics. Python 3.11+."""
from pathlib import Path
import argparse
import hashlib
import json
import re

from exact import APP, TEST, check, digest
from names import LINES, adjusted

HERE = Path(__file__).resolve().parent
MODIFIED = "034c8aa562dcf83f0d63749fcfc6d9571b8b41800129a098e26f771a1d3a4353"
CASES = {
    "block_in_place_during_dump", "current_thread", "multi_thread",
    "dump_of_parked_workers::one_worker", "dump_of_parked_workers::two_workers",
    "dump_of_parked_workers::many_workers", "future_completes_during_trace::current_thread",
    "future_completes_during_trace::multi_thread", "local_runtime_foreign_dump_does_not_poll_on_wrong_thread",
    "notified_during_tracing", "self_wake_during_tracing_current_thread",
}


def read(folder, arm):
    return json.loads((folder / f"{arm}.json").read_text())


def validate(arm, report, names):
    check(report["program"] == names["program"] == arm, "wrong program")
    check((report["app_sha256"], report["tests_sha256"]) == (APP, TEST), "source hashes")
    check(names["source"] == MODIFIED, "assertion variant")
    links = {report["app_link"], report["tests_link"]}
    check(len(links) == 2 and all(re.fullmatch("[0-9a-f]{64}", s) for s in links), "link hashes")
    check(names["original_link"] == report["tests_link"], "original test link")
    check(len(report["runs"]) == 10, "signal count")
    for run in report["runs"]:
        check(run["exit"] == 0 and run["tasks"] == 2, "process result")
        check(len(run["frames"]) == 2 and all(len(samples) == 4 and
              all(seen is True for seen in samples) for samples in run["frames"]), "wait stack")
    expected = {case: "passed" for case in CASES}
    if arm == "unslow":
        expected.update(dict.fromkeys(LINES, "failed"))
    check(report["outcomes"] == expected, "original outcomes")
    check(names["checks"] == dict.fromkeys(LINES, "passed"), "variant outcomes")
    return links


def verify(folder=HERE, source=None):
    if source is not None:
        original = source / "tokio/tests/dump.rs"
        check(digest(source / "examples/dump.rs") == APP and digest(original) == TEST,
              "wrong upstream files")
        check(hashlib.sha256(adjusted(original.read_text()).encode()).hexdigest() == MODIFIED,
              "adjusted test hash")
    seen = set()
    for arm in ("stock", "unslow"):
        report = read(folder, arm)
        links = validate(arm, report, read(folder, arm + "-names"))
        check(not seen.intersection(links), "same test or example binary in both arms")
        seen.update(links)
        passed = sum(v == "passed" for v in report["outcomes"].values())
        print(f"{arm}  10/10 signals  {passed}/11 exact tests  2/2 adapted assertions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=HERE)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    verify(args.data, args.source)
