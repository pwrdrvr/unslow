"""Include application callers when examining inlined external placement."""
import csv
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import inspect_native as native


def select(symbol):
    demangled = native.normalize(symbol)
    if demangled.startswith(("requests::owner::run", "requests::main", "requests::measure",
                              "unslow::context::root_owner", "unslow::scheduler::external::", "<unslow::scheduler::watch::Watch>::", "unslow::scheduler::watch::")):
        return demangled
    entry = re.fullmatch(
        r"(?:<)?unslow::runtime::(Handle|Runtime)>?::(spawn(?:_inner)?)(?:::<.*>)?",
        demangled)
    if entry:
        return entry[1] + "::" + entry[2]
    return scheduler_method(symbol)


if __name__ == "__main__":
    scheduler_method = native.name
    native.name = select
    native.main()
