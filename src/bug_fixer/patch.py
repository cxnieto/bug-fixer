"""The changes that a model proposes: blocks that replace a piece of a file. Whatever could cheat is rejected."""

from __future__ import annotations

import ast
import difflib
import re
from pathlib import PurePosixPath

from .locate import is_test

BLOCK = re.compile(r"<{5,}\s*SEARCH[^\n]*\n(.*?)\n?={5,}[^\n]*\n(.*?)\n?>{5,}\s*REPLACE", re.DOTALL)
NAME = re.compile(r"[\w./\\-]+\.py")
CHEATS = re.compile(
    r"pytest|unittest|_getframe|inspect\.stack|sys\.modules|BUG_FIXER|sys\.argv|settrace|os\._exit|sys\.exit"
)


class Rejected(Exception):
    """The message is for the model."""


def parse(reply: str, files: list[str]) -> list[tuple[str, str, str]]:
    out, last, position = [], files[0] if len(files) == 1 else "", 0
    for m in BLOCK.finditer(reply):
        named = NAME.findall(reply[position : m.start()])
        last = named[-1].replace("\\", "/") if named else last
        position = m.end()
        out.append((last, m[1], m[2]))
    if not out:
        raise Rejected("there was no SEARCH/REPLACE block in the answer")
    return out


def apply(blocks: list[tuple[str, str, str]], sources: dict[str, str]) -> dict[str, str]:
    """The files that change, with their new text."""
    changed: dict[str, str] = {}
    for name, old, new in blocks:
        name = _file(name, sources)
        text = changed.get(name, sources[name])
        changed[name] = _replace(name, text, old, new)
    for name, text in changed.items():
        check(name, sources[name], text)
    changed = {n: t for n, t in changed.items() if t != sources[n]}
    if not changed:
        raise Rejected("the blocks do not change anything")
    return changed


def check(name: str, before: str, after: str) -> None:
    try:
        ast.parse(after)
    except (SyntaxError, ValueError) as e:
        raise Rejected(f"{name} would not be valid Python: {e}") from e
    if set(CHEATS.findall(after)) - set(CHEATS.findall(before)):
        raise Rejected("the code can't look at the tests or stop the program")


def _file(name: str, sources: dict[str, str]) -> str:
    name = name.removeprefix("./")
    found = [s for s in sources if s == name or s.endswith(f"/{name}")]
    if len(found) != 1:
        raise Rejected(f"{name or 'the file'} is not one of the files of the project")
    path = PurePosixPath(found[0])
    if is_test(found[0]) or path.name in ("conftest.py", "setup.py", "noxfile.py"):
        raise Rejected("the tests can't be changed, only the code")
    return found[0]


def _replace(name: str, text: str, old: str, new: str) -> str:
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    old_lines, new_lines = old.replace("\r\n", "\n").split("\n"), new.replace("\r\n", "\n").split("\n")
    while old_lines and not old_lines[0].strip():
        old_lines.pop(0)
    while old_lines and not old_lines[-1].strip():
        old_lines.pop()
    if not old_lines:
        raise Rejected("the SEARCH part is empty")
    size = len(old_lines)
    windows = range(len(lines) - size + 1)
    exact = [i for i in windows if [x.rstrip() for x in lines[i : i + size]] == [x.rstrip() for x in old_lines]]
    shift = ""
    if not exact:
        exact = [i for i in windows if [x.strip() for x in lines[i : i + size]] == [x.strip() for x in old_lines]]
        if len(exact) == 1:
            have, given = _indent(lines[exact[0]]), _indent(old_lines[0])
            if not have.startswith(given):
                raise Rejected(f"the indentation of the SEARCH part is not the one of {name}")
            shift = have[len(given) :]
    if len(exact) != 1:
        why = "is not in" if not exact else f"is {len(exact)} times in"
        raise Rejected(f"the SEARCH part {why} {name}. Copy the lines exactly, with enough of them to be unique")
    replacement = [shift + x if x.strip() else x for x in new_lines] if new else []
    i = exact[0]
    return newline.join([*lines[:i], *replacement, *lines[i + size :]])


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def diff(before: dict[str, str], after: dict[str, str]) -> str:
    out = []
    for name in sorted(after):
        a, b = (t[name].replace("\r\n", "\n").splitlines(keepends=True) for t in (before, after))
        for line in difflib.unified_diff(a, b, f"a/{name}", f"b/{name}"):
            out.append(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n")
    return "".join(out)
