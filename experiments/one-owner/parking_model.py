"""Explore wake delivery to two roots sharing a condition variable.

Each caller tries to sleep until its own root is ready. A root gets at most
one external wake. There is also one optional shared broadcast and one
optional spurious return. A ready root may be polled once and then exits.
This abstracts the queue mutex and atomic modification orders, not code
generation, scheduler fairness or all possible executions of the runtime.
"""

from collections import deque
from typing import NamedTuple

CHECK, ARM, COMMIT, GAP, ASLEEP, RETURN, DONE = range(7)
CALLERS = (0, 1)
MUTATIONS = ("overwrite", "early-unlock", "clear-ready", "notify-one")


class State(NamedTuple):
    phases: tuple = (CHECK, CHECK)
    ready: int = 0
    signals: int = 0
    waiting: bool = False
    shared: bool = True
    spurious: bool = True

    def move(self, caller, phase, **changes):
        steps = list(self.phases)
        steps[caller] = phase
        return self._replace(phases=tuple(steps), **changes)


def broadcast(s, variant):
    if not s.waiting:
        yield s
        return
    s = s._replace(waiting=False)
    for i in CALLERS:
        if s.phases[i] == ASLEEP:
            if variant == "notify-one":
                yield s.move(i, RETURN)
            else:
                s = s.move(i, RETURN)
    if variant != "notify-one" or ASLEEP not in s.phases:
        yield s


def successors(s, variant):
    # The caller holds the queue lock from its last check through wait.
    locked = any(step in (ARM, COMMIT) for step in s.phases)
    for i, step in enumerate(s.phases):
        bit = 1 << i
        if not s.ready & bit:
            # This atomic swap can interleave even while a caller holds
            # the queue lock. An ARMED result requires a later signal.
            armed = step in (COMMIT, GAP, ASLEEP, RETURN)
            yield (
                f"wake {i}",
                s._replace(ready=s.ready | bit, signals=s.signals | (bit if armed else 0)),
            )
        if not locked and s.signals & bit:
            for after in broadcast(s._replace(signals=s.signals ^ bit), variant):
                yield f"notify {i}", after
        if step == CHECK and not locked:
            yield f"check {i}", s.move(i, DONE if s.ready & bit else ARM)
        elif step == ARM:
            if s.ready & bit and variant != "overwrite":
                yield f"avoid sleep {i}", s.move(i, CHECK)
            else:
                # The mutant forgets a wake at the check-to-CAS boundary.
                yield f"arm {i}", s.move(i, COMMIT, ready=s.ready & ~bit)
        elif step == COMMIT:
            next_step = GAP if variant == "early-unlock" else ASLEEP
            yield f"commit {i}", s.move(i, next_step, waiting=True)
        elif step == GAP:
            yield f"late wait {i}", s.move(i, ASLEEP)
        elif step == ASLEEP and s.spurious:
            yield f"spurious {i}", s.move(i, RETURN, spurious=False)
        elif step == RETURN and not locked:
            keep = s.ready if variant != "clear-ready" else s.ready & ~bit
            yield f"disarm {i}", s.move(i, CHECK, ready=keep)
    if not locked and s.shared:
        for after in broadcast(s._replace(shared=False), variant):
            yield "other signal", after


def explore(variant="current"):
    """Return an example where progress requires a new event, if one exists."""
    # Track which roots already received their one wake even if the
    # mutation incorrectly overwrites the READY bit.
    start = State(), 0
    seen = {start}
    pending = deque([(start, ())])
    while pending:
        (s, sent), history = pending.popleft()
        if not s.signals and all(p in (DONE, ASLEEP) for p in s.phases):
            if any(sent & (1 << i) and s.phases[i] == ASLEEP for i in CALLERS):
                return len(seen), history
        for label, nxt in successors(s, variant):
            published = nxt.ready & ~s.ready
            if published & sent:
                continue
            key = nxt, sent | published
            if key not in seen:
                seen.add(key)
                pending.append((key, history + (label,)))
    return len(seen), None


if __name__ == "__main__":
    for version in ("current", *MUTATIONS):
        states, example = explore(version)
        print(version, states, "states,", " -> ".join(example) if example else "no missed wake")
        if (example is None) != (version == "current"):
            raise SystemExit("unexpected wake result")
