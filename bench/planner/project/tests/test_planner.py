import pytest

from planner.intervals import free, merge, rooms
from planner.tasks import Cache, Cycle, finish, order


def test_merge():
    assert merge([(5, 7), (1, 3), (2, 4)]) == [(1, 4), (5, 7)]


def test_merge_touching():
    assert merge([(1, 2), (2, 3)]) == [(1, 3)]


def test_merge_inside():
    assert merge([(1, 10), (2, 3)]) == [(1, 10)]


def test_free():
    assert free([(9, 10), (12, 13)], 8, 17) == [(8, 9), (10, 12), (13, 17)]


def test_free_with_minimum():
    assert free([(9, 10), (12, 13)], 8, 14, least=2) == [(10, 12)]


def test_free_starts_busy():
    assert free([(7, 9)], 8, 12) == [(9, 12)]


def test_rooms():
    assert rooms([(1, 4), (2, 5), (6, 8)]) == 2


def test_rooms_one_after_another():
    assert rooms([(1, 2), (2, 3)]) == 1


def test_order():
    assert order({"cook": ["buy"], "eat": ["cook"], "buy": []}) == ["buy", "cook", "eat"]


def test_order_uses_the_alphabet():
    assert order({"b": [], "a": [], "c": ["b"]}) == ["a", "b", "c"]


def test_order_adds_tasks_that_are_only_named():
    assert order({"eat": ["buy"]}) == ["buy", "eat"]


def test_cycle():
    with pytest.raises(Cycle):
        order({"a": ["b"], "b": ["a"]})


def test_order_does_not_change_its_input():
    tasks = {"b": {"a"}, "a": set()}
    order(tasks)
    assert tasks == {"b": {"a"}, "a": set()}


def test_finish():
    assert finish({"c": ["a", "b"], "a": [], "b": []}, {"a": 2, "b": 5, "c": 1}) == {"a": 2, "b": 5, "c": 6}


def test_cache_forgets_the_oldest():
    cache = Cache(2)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.get("a")
    cache.put("c", 3)
    assert (cache.get("a"), cache.get("b"), cache.get("c"), len(cache)) == (1, None, 3, 2)


def test_cache_counts():
    cache = Cache(1)
    cache.put("a", 0)
    assert cache.get("a") == 0 and cache.get("x", 9) == 9
    assert (cache.hits, cache.misses) == (1, 1)


def test_writing_again_counts_as_using():
    cache = Cache(2)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("a", 3)
    cache.put("c", 4)
    assert cache.get("a") == 3 and cache.get("b") is None
