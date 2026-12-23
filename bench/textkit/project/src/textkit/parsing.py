import re

UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def seconds(text):
    """'1h30m' is 5400. Each unit goes once, from the biggest to the smallest."""
    found = re.findall(r"(\d+)([a-z])", text)
    if not found or "".join(n + u for n, u in found) != text.replace(" ", ""):
        raise ValueError(f"not a duration: {text}")
    total, last = 0, float("inf")
    for number, unit in found:
        if unit not in UNITS or UNITS[unit] >= last:
            raise ValueError(f"not a duration: {text}")
        last = UNITS[unit]
        total += int(number) * last
    return total


def duration(total):
    """The opposite of seconds()."""
    if total < 0:
        return "-" + duration(-total)
    out = ""
    for unit, size in UNITS.items():
        number, total = divmod(total, size)
        if number:
            out += f"{number}{unit}"
    return out or "0s"


def fill(template, values):
    """Changes {name} for its value. {{ and }} are written as { and }."""
    out, i = [], 0
    while i < len(template):
        two = template[i : i + 2]
        if two in ("{{", "}}"):
            out.append(two[0])
            i += 2
        elif template[i] == "{":
            end = template.find("}", i)
            if end == -1:
                raise ValueError("a { is not closed")
            out.append(str(values[template[i + 1 : end].strip()]))
            i = end + 1
        else:
            out.append(template[i])
            i += 1
    return "".join(out)


def csv_line(line, separator=","):
    """The cells of a line. Between quotes, separators are text and two quotes are one."""
    cells, now, quoted, i = [], "", False, 0
    while i < len(line):
        c = line[i]
        if quoted and line[i : i + 2] == '""':
            now += '"'
            i += 1
        elif c == '"':
            quoted = not quoted
        elif c == separator and not quoted:
            cells.append(now)
            now = ""
        else:
            now += c
        i += 1
    if quoted:
        raise ValueError("the quotes are not closed")
    return [*cells, now]
