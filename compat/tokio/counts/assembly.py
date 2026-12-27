"""Add direct metric getter names to the root's linked-code counter."""
import re
import sys
sys.path.insert(0, sys.argv[1])
import inspect_native

original = inspect_native.name
methods = re.compile(
    r"(?:<)?(?:unslow::runtime::Metrics|tokio::runtime::metrics::runtime::RuntimeMetrics)"
    r"(?:>)?::(num_alive_tasks|spawned_tasks_count)"
)


def name(symbol):
    if matched := methods.fullmatch(inspect_native.normalize(symbol)):
        return matched[1]
    return original(symbol)


inspect_native.name = name
inspect_native.main()
