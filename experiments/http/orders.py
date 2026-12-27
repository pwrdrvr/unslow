"""Reproducible random order with balanced treatment positions and pair adjacency."""

import hashlib
from run import ORDERS, require


def shuffle(names, seed, *parts):
    def rank(name):
        key = "/".join(str(x) for x in (seed, *parts, name))
        return hashlib.sha256(key.encode()).digest()

    return sorted(names, key=rank)


def order(arms, seed, block, *parts):
    size = len(arms)
    require(size in (2, 4) and len(set(arms)) == size, "two or four distinct arms")
    cycle, pos = divmod(block, size)
    square = ORDERS if size == 4 else ((0, 1), (1, 0))
    labels = shuffle(arms, seed, *parts, cycle, "labels")
    row = shuffle(range(size), seed, *parts, cycle, "rows")[pos]
    return [labels[i] for i in square[row]]
