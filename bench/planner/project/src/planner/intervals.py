"""Intervals are pairs of numbers (start, end). The end is not included."""


def merge(intervals):
    """Joins the ones that overlap or touch."""
    out = []
    for start, end in sorted(intervals):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def free(busy, start, end, least=1):
    """The gaps between start and end that last `least` or more."""
    out, now = [], start
    for a, b in merge(busy):
        if a >= end:
            break
        if a - now >= least:
            out.append((now, a))
        now = max(now, b)
    if end - now >= least:
        out.append((now, end))
    return out


def rooms(meetings):
    """How many rooms are needed at the same time."""
    changes = sorted([(a, 1) for a, _ in meetings] + [(b, -1) for _, b in meetings])
    now = most = 0
    for _, change in changes:
        now += change
        most = max(most, now)
    return most
