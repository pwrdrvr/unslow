"""Summarize linked caller wake paths, including cold blocks and unwind sites."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import inspect_native as native


def select(symbol):
    prefix = "<unslow::scheduler::current_thread::"
    names = {
        prefix + name + ">::" + op: name.split()[0] + "::" + op
        for name, ops in (
            ("Root as alloc::task::Wake", ("wake", "wake_by_ref")),
            ("Root", ("arm", "disarm")),
            ("Driver as core::ops::drop::Drop", ("drop",)),
        )
        for op in ops
    }
    return names.get(native.normalize(symbol))


if __name__ == "__main__":
    native.name = select
    native.main()
