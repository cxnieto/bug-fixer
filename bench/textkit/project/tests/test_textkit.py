import pytest

from textkit.layout import slug, table, wrap
from textkit.parsing import csv_line, duration, fill, seconds


def test_slug():
    assert slug("  ¡Canción del Año, 2026! ") == "cancion-del-ano-2026"


def test_slug_cuts_between_words():
    assert slug("one two three", 8) == "one-two"


def test_slug_with_exact_size():
    assert slug("one two", 7) == "one-two"
    assert slug("one two three", 7) == "one-two"


def test_wrap():
    assert wrap("the quick brown fox", 9) == ["the quick", "brown fox"]


def test_wrap_long_word():
    assert wrap("a abcdefgh b", 3) == ["a", "abc", "def", "gh", "b"]


def test_wrap_nothing():
    assert wrap("   ", 5) == []


def test_table():
    assert table([["pen", 5], ["notebook", 12]], ["name", "price"]) == (
        "name      price\n--------  -----\npen           5\nnotebook     12"
    )


def test_table_without_head():
    assert table([["a", "b"]]) == "a  b"
    assert table([]) == ""


def test_seconds():
    assert seconds("1h30m") == 5400
    assert seconds("2d") == 172800


@pytest.mark.parametrize("text", ["", "abc", "1h2h", "5m1h", "1x", "1h-"])
def test_seconds_bad(text):
    with pytest.raises(ValueError):
        seconds(text)


def test_duration():
    assert duration(5400) == "1h30m"
    assert duration(0) == "0s"
    assert duration(-61) == "-1m1s"


def test_fill():
    assert fill("Hi { name }, {{not me}}", {"name": "Ana"}) == "Hi Ana, {not me}"


def test_fill_not_closed():
    with pytest.raises(ValueError):
        fill("Hi {name", {"name": "Ana"})


def test_csv_line():
    assert csv_line('a,"b,c",d') == ["a", "b,c", "d"]
    assert csv_line('"say ""hi""",x') == ['say "hi"', "x"]


def test_csv_empty_cells():
    assert csv_line("a,,") == ["a", "", ""]


def test_csv_not_closed():
    with pytest.raises(ValueError):
        csv_line('a,"b')
