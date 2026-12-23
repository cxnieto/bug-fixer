"""Money as whole cents, so that adding never loses anything."""


def divide(amount: int, by: int) -> int:
    """Rounds half away from zero, as people do on paper."""
    sign = -1 if (amount < 0) != (by < 0) else 1
    amount, by = abs(amount), abs(by)
    return sign * ((amount * 2 + by) // (by * 2))


def percent(amount: int, points: int) -> int:
    """`points` are hundredths of one percent: 700 is 7%."""
    return divide(amount * points, 10_000)


def split(amount: int, parts: int) -> list[int]:
    """Equal parts that add up to the amount. The cents left over go to the first ones."""
    if parts < 1:
        raise ValueError("parts has to be at least 1")
    base, left = divmod(amount, parts)
    return [base + 1 if i < left else base for i in range(parts)]


def show(amount: int) -> str:
    sign = "-" if amount < 0 else ""
    whole, cents = divmod(abs(amount), 100)
    return f"{sign}${whole:,}.{cents:02d}"
