from __future__ import annotations

from dataclasses import dataclass, field

from .money import percent


@dataclass
class Line:
    name: str
    price: int
    quantity: int = 1
    tax: int = 700

    @property
    def subtotal(self) -> int:
        return self.price * self.quantity


@dataclass
class Invoice:
    lines: list[Line] = field(default_factory=list)
    discount: int = 0
    payments: list[int] = field(default_factory=list)

    def add(self, line: Line) -> None:
        """The same product at the same price goes in one line."""
        for old in self.lines:
            if (old.name, old.price, old.tax) == (line.name, line.price, line.tax):
                old.quantity += line.quantity
                return
        self.lines.append(line)

    def remove(self, name: str, quantity: int | None = None) -> None:
        """Without a quantity, removes the whole line."""
        for line in list(self.lines):
            if line.name == name:
                if quantity is None or quantity >= line.quantity:
                    self.lines.remove(line)
                else:
                    line.quantity -= quantity
                return
        raise KeyError(name)

    @property
    def subtotal(self) -> int:
        return sum(line.subtotal for line in self.lines)

    @property
    def discounted(self) -> int:
        return self.subtotal - percent(self.subtotal, self.discount)

    def taxes(self) -> dict[int, int]:
        """The tax of each rate, over the price after the discount."""
        groups: dict[int, int] = {}
        for line in self.lines:
            groups[line.tax] = groups.get(line.tax, 0) + line.subtotal
        return {rate: percent(base - percent(base, self.discount), rate) for rate, base in groups.items() if rate}

    @property
    def total(self) -> int:
        return self.discounted + sum(self.taxes().values())

    @property
    def balance(self) -> int:
        return self.total - sum(self.payments)

    def pay(self, amount: int) -> int:
        """Takes what is needed and returns the change."""
        if amount <= 0:
            raise ValueError("a payment has to be above zero")
        taken = min(amount, self.balance)
        if taken > 0:
            self.payments.append(taken)
        return amount - taken

    @property
    def status(self) -> str:
        if self.balance <= 0:
            return "paid"
        return "partial" if self.payments else "open"
