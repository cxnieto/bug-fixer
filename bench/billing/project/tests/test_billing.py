import pytest

from billing.invoice import Invoice, Line
from billing.money import divide, percent, show, split


def test_divide_rounds_half_up():
    assert divide(5, 2) == 3
    assert divide(4, 3) == 1


def test_divide_negative():
    assert divide(-5, 2) == -3


def test_percent():
    assert percent(1000, 700) == 70


def test_split_adds_up():
    assert split(100, 3) == [34, 33, 33]


def test_split_needs_parts():
    with pytest.raises(ValueError):
        split(100, 0)


def test_show():
    assert show(123456) == "$1,234.56"
    assert show(-5) == "-$0.05"


def test_same_product_goes_together():
    invoice = Invoice()
    invoice.add(Line("pen", 100))
    invoice.add(Line("pen", 100, 2))
    assert [line.quantity for line in invoice.lines] == [3]


def test_same_name_with_other_price_goes_apart():
    invoice = Invoice()
    invoice.add(Line("pen", 100))
    invoice.add(Line("pen", 90))
    assert len(invoice.lines) == 2


def test_remove():
    invoice = Invoice([Line("pen", 100, 3), Line("ink", 500)])
    invoice.remove("pen", 1)
    assert invoice.lines[0].quantity == 2
    invoice.remove("pen")
    assert [line.name for line in invoice.lines] == ["ink"]


def test_remove_missing():
    with pytest.raises(KeyError):
        Invoice().remove("pen")


def test_total_with_discount_and_taxes():
    invoice = Invoice([Line("pen", 1000, 2), Line("book", 1000, 1, tax=0)], discount=1000)
    assert invoice.discounted == 2700
    assert invoice.taxes() == {700: 126}
    assert invoice.total == 2826


def test_payments():
    invoice = Invoice([Line("book", 1000, tax=0)])
    assert invoice.status == "open"
    assert invoice.pay(400) == 0
    assert (invoice.status, invoice.balance) == ("partial", 600)
    assert invoice.pay(1000) == 400
    assert (invoice.status, invoice.balance) == ("paid", 0)


def test_payment_above_zero():
    with pytest.raises(ValueError):
        Invoice().pay(0)
