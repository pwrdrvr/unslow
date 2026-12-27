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
    require(size in (2, 4, 8) and len(set(arms)) == size, "two, four or eight distinct arms")
    cycle, pos = divmod(block, size)
    square = ORDERS if size == 4 else ((0, 1), (1, 0))
    if size == 8:
        square = tuple(tuple((k + i) % 8 for i in (0, 1, 7, 2, 6, 3, 5, 4)) for k in range(8))
    labels = shuffle(arms, seed, *parts, cycle, "labels")
    row = shuffle(range(size), seed, *parts, cycle, "rows")[pos]
    return [labels[i] for i in square[row]]
