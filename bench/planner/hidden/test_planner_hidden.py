import itertools
import random

import pytest

from planner.intervals import free, merge, rooms
from planner.tasks import Cache, Cycle, finish, order


def cells(intervals):
    return {x for a, b in intervals for x in range(a, b)}


@pytest.mark.parametrize("seed", range(40))
def test_intervals(seed):
    rng = random.Random(seed)
    some = [(a, a + rng.randint(1, 6)) for a in (rng.randint(0, 25) for _ in range(rng.randint(0, 7)))]
    before = list(some)
    merged = merge(some)
    assert some == before and cells(merged) == cells(some)
    assert all(a[1] < b[0] for a, b in itertools.pairwise(merged))
    gaps = free(some, 5, 20)
    assert cells(gaps) == set(range(5, 20)) - cells(some) and gaps == merge(gaps)
    assert free(some, 5, 20, least=3) == [(a, b) for a, b in gaps if b - a >= 3]
    assert rooms(some) == max((sum(a <= x < b for a, b in some) for x in range(40)), default=0)


@pytest.mark.parametrize("seed", range(20))
def test_order(seed):
    rng = random.Random(seed)
    names = "abcdefg"
    tasks = {n: rng.sample(names[:i], rng.randint(0, i)) for i, n in enumerate(names)}
    items = list(tasks.items())
    rng.shuffle(items)
    found = order(dict(items))
    valid = (p for p in itertools.permutations(names) if all(p.index(b) < p.index(n) for n in names for b in tasks[n]))
    assert found == list(next(valid))


def test_finish_and_cycles():
    hours = {"a": 3, "b": 2, "c": 4, "d": 1}
    assert finish({"b": ["a"], "c": ["a"], "d": ["b", "c"]}, hours) == {"a": 3, "b": 5, "c": 7, "d": 8}
    assert order({}) == [] and finish({}, {}) == {}
    with pytest.raises(Cycle, match="a, b, c"):
        order({"a": ["c"], "b": ["a"], "c": ["b"], "d": []})
    with pytest.raises(Cycle):
        order({"a": ["a"]})


@pytest.mark.parametrize("size", [1, 2, 3])
def test_cache(size):
    rng = random.Random(size)
    cache, model, hits = Cache(size), [], 0
    for step in range(300):
        key = rng.randint(0, 4)
        found = next((v for k, v in model if k == key), None)
        if rng.random() < 0.5:
            assert cache.get(key) == found
            hits += found is not None
            if found is not None:
                model = [x for x in model if x[0] != key] + [(key, found)]
        else:
            cache.put(key, step)
            model = ([x for x in model if x[0] != key] + [(key, step)])[-size:]
        assert len(cache) == len(model)
    assert cache.hits == hits
    with pytest.raises(ValueError):
        Cache(0)
