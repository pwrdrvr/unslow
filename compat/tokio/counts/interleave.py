"""Small sequential model of the two admission counters and a shared completion counter.

One permanent job, one injector and one local submitter. Each submitter
repeatedly starts and completes one temporary job. Explore all placements
of the reader between their steps. This models the count algorithm only.
It is not a memory-model proof or an execution of the Rust code.
"""
from collections import Counter
from functools import lru_cache


def explore(reader, jobs=2):
    # i and l count alternating admissions and retirements, not job IDs.
    # The initial suspended job is an external admission.
    @lru_cache(None)
    def visit(i, l, cursor, history, lowest, highest):
        data = {"e": 1 + (i + 1)//2, "l": (l + 1)//2, "r": i//2 + l//2}
        live = data["e"] + data["l"] - data["r"]
        if cursor:
            lowest, highest = min(lowest, live), max(highest, live)
        else:
            lowest = highest = live
        kind = reader[cursor]
        if kind == "!":
            value = live
            done = "fallback"
        else:
            values = history + (data[kind],)
            done = None
            if reader == "relrelr!":
                if len(values) in (4, 7) and values[-4] == values[-1]:
                    value = values[-3] + values[-2] - values[-1]
                    done = "stable" if len(values) == 4 else "retried"
            elif len(values) == len(reader):
                fields = dict(zip(reader, values, strict=True))
                value = fields["e"] + fields["l"] - fields["r"]
                done = "naive"
        if done:
            label = "low" if value < lowest else "high" if value > highest else done
            outcomes = Counter({label: 1})
        else:
            outcomes = visit(i, l, cursor + 1, values, lowest, highest).copy()
        if i < 2*jobs:
            outcomes.update(visit(i+1, l, cursor, history, lowest, highest))
        if l < 2*jobs:
            outcomes.update(visit(i, l+1, cursor, history, lowest, highest))
        return outcomes
    return visit(0, 0, 0, (), 1, 1)


if __name__ == "__main__":
    for order in ("elr", "rel", "relrelr!"):
        print(order, sorted(explore(order).items()))
