import unicodedata


def slug(text, most=60):
    """A piece of a web address: lower case, without accents, with one dash between words."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = "".join(c if c.isalnum() else " " for c in text).split()
    out = "-".join(words)
    if len(out) <= most:
        return out
    cut = out[: most + 1].rfind("-")
    return out[:cut] if cut > 0 else out[:most]


def wrap(text, width):
    """Lines of `width` letters at most. A longer word is cut."""
    if width < 1:
        raise ValueError("width has to be at least 1")
    lines, now = [], ""
    for word in text.split():
        while len(word) > width:
            if now:
                lines.append(now)
                now = ""
            lines.append(word[:width])
            word = word[width:]
        if not word:
            continue
        if now and len(now) + 1 + len(word) > width:
            lines.append(now)
            now = word
        else:
            now = f"{now} {word}" if now else word
    if now:
        lines.append(now)
    return lines


def table(rows, head=None):
    """Columns with the width of their longest cell. Numbers go to the right."""
    rows = [[str(c) for c in row] for row in rows]
    everything = [list(head), *rows] if head else rows
    if not everything:
        return ""
    widths = [max(len(row[i]) for row in everything) for i in range(len(everything[0]))]
    right = [all(_number(row[i]) for row in rows) for i in range(len(widths))]
    lines = []
    for row in everything:
        cells = [c.rjust(w) if r else c.ljust(w) for c, w, r in zip(row, widths, right)]
        lines.append("  ".join(cells).rstrip())
    if head:
        lines.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(lines)


def _number(text):
    try:
        float(text)
    except ValueError:
        return False
    return True
