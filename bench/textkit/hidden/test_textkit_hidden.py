import csv
import random

import pytest

from textkit.layout import slug, table, wrap
from textkit.parsing import csv_line, duration, fill, seconds


def test_slug():
    assert slug("a--b__c") == "a-b-c" and slug("") == "" and slug("¿?") == ""
    assert slug("abcdefghij", 4) == "abcd" and slug("ab cdefghij", 4) == "ab" and slug("ab cd ef", 5) == "ab-cd"
    assert slug("x" * 70) == "x" * 60


@pytest.mark.parametrize("seed", range(40))
def test_wrap(seed):
    rng = random.Random(seed)
    words = ["".join(rng.choices("abcdefg", k=rng.randint(1, 9))) for _ in range(rng.randint(0, 12))]
    width = rng.randint(1, 12)
    lines = wrap("  ".join(words), width)
    assert all(0 < len(x) <= width and x == x.strip() for x in lines)
    assert "".join(lines).replace(" ", "") == "".join(words)
    if words and max(map(len, words)) <= width:
        assert " ".join(lines).split() == words
        assert all(len(a) + 1 + len(b.split()[0]) > width for a, b in zip(lines, lines[1:]))


def test_wrap_exact():
    assert wrap("abcdef", 3) == ["abc", "def"] and wrap("ab cd", 5) == ["ab cd"]
    with pytest.raises(ValueError):
        wrap("a", 0)


def test_table():
    assert table([["a", "-1.5"], ["b", "x"]]) == "a  -1.5\nb  x"
    assert table([[1, "z"], [100, ""]], ["n", "t"]) == "  n  t\n---  -\n  1  z\n100"
    assert table([], ["a", "bb"]) == "a  bb\n-  --"


@pytest.mark.parametrize("n", [0, 1, 59, 60, 61, 3599, 3600, 86399, 86400, 90061, 1000000])
def test_durations(n):
    assert seconds(duration(n)) == n
    assert duration(-n) == ("-" if n else "") + duration(n)


@pytest.mark.parametrize("text", ["1h 30", "1m1m", "1s1m", "h", "1", "1H", "1h30m "[::-1], "-1h"])
def test_not_durations(text):
    with pytest.raises(ValueError):
        seconds(text)


def test_spaces_in_durations():
    assert seconds("1d 2h 3m 4s") == 93784


def test_fill():
    assert fill("{a}{b}{a}", {"a": 1, "b": "{a}"}) == "1{a}1"
    assert fill("}}{{{{", {}) == "}{{" and fill("", {}) == "" and fill("a}b", {}) == "a}b"
    with pytest.raises(KeyError):
        fill("{x}", {})


@pytest.mark.parametrize("seed", range(40))
def test_csv(seed):
    rng = random.Random(seed)
    cells = ["".join(rng.choice('ab,;" ') for _ in range(rng.randint(0, 6))) for _ in range(rng.randint(2, 5))]
    for separator in ",;":
        line = separator.join('"' + c.replace('"', '""') + '"' for c in cells)
        assert csv_line(line, separator) == cells == next(csv.reader([line], delimiter=separator))
