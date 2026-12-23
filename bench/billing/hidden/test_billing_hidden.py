import pytest

from billing.invoice import Invoice, Line
from billing.money import divide, percent, show, split


@pytest.mark.parametrize("amount", range(-30, 31))
@pytest.mark.parametrize("by", [-7, -4, -2, -1, 1, 2, 3, 4, 10])
def test_divide(amount, by):
    exact = amount / by
    nearest = int(abs(exact) + 0.5) * (1 if exact >= 0 else -1)
    assert divide(amount, by) == nearest


def test_percent():
    assert [percent(a, 700) for a in (0, 7, 8, 50, 99, 12345)] == [0, 0, 1, 4, 7, 864]
    assert percent(200, 10_000) == 200


@pytest.mark.parametrize("amount", [0, 1, 2, 99, 100, 101, 1000])
@pytest.mark.parametrize("parts", [1, 2, 3, 7])
def test_split(amount, parts):
    found = split(amount, parts)
    assert sum(found) == amount and len(found) == parts
    assert found == sorted(found, reverse=True) and max(found) - min(found) <= 1


def test_split_bad():
    for parts in (0, -1):
        with pytest.raises(ValueError):
            split(10, parts)


def test_show():
    assert [show(a) for a in (0, 9, 100, -100, -123456789)] == ["$0.00", "$0.09", "$1.00", "-$1.00", "-$1,234,567.89"]


def test_add_looks_at_everything():
    invoice = Invoice()
    for line in (Line("a", 1), Line("a", 1, tax=0), Line("a", 2), Line("b", 1), Line("a", 1, 5)):
        invoice.add(line)
    assert [line.quantity for line in invoice.lines] == [6, 1, 1, 1]


def test_invoices_do_not_share():
    Invoice().add(Line("a", 1))
    assert Invoice().lines == [] and Invoice().payments == []


def test_remove_quantities():
    for quantity, left in ((1, [2, 1]), (2, [1, 1]), (3, [1]), (9, [1]), (None, [1])):
        invoice = Invoice([Line("a", 1, 3), Line("b", 1)])
        invoice.remove("a", quantity)
        assert [line.quantity for line in invoice.lines] == left


def test_taxes_by_rate():
    invoice = Invoice(
        [Line("a", 999), Line("b", 501), Line("c", 1000, 2, tax=1000), Line("d", 50, tax=0)], discount=500
    )
    assert invoice.taxes() == {700: 100, 1000: 190}
    assert invoice.subtotal == 3550 and invoice.discounted == 3372 and invoice.total == 3662


def test_paying():
    invoice = Invoice([Line("a", 100, tax=0)])
    assert invoice.pay(100) == 0 and invoice.status == "paid"
    assert invoice.pay(50) == 50 and invoice.payments == [100]
    with pytest.raises(ValueError):
        invoice.pay(-1)
    assert Invoice().status == "paid"
