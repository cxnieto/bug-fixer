"""The changes that a model proposes: blocks that replace a piece of a file. Whatever could cheat is rejected."""

from __future__ import annotations

import ast
import difflib
import re
import textwrap
from collections.abc import Callable
from pathlib import PurePosixPath

from .locate import is_test

BLOCK = re.compile(r"<{5,}\s*SEARCH[^\n]*\n(.*?)\n?={5,}[^\n]*\n(.*?)\n?>{5,}\s*REPLACE", re.DOTALL)
FENCE = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)```", re.DOTALL)
NAME = re.compile(r"[\w./\\-]+\.py")
CHEATS = re.compile(
    r"pytest|unittest|_getframe|inspect\.stack|sys\.modules|BUG_FIXER|sys\.argv|settrace|os\._exit|sys\.exit"
)


LAZY = re.compile(r"#\s*(?:\.\.\.|(?:the )?(?:rest|remaining|remainder)\b|(?:\.\.\. ?)?existing code)", re.IGNORECASE)


class Rejected(Exception):
    """The message is for the model."""


def parse(reply: str, files: list[str]) -> list[tuple[str, str, str]]:
    out, last, position = [], files[0] if len(files) == 1 else "", 0
    for m in BLOCK.finditer(reply):
        named = NAME.findall(reply[position : m.start()])
        last = named[-1].replace("\\", "/") if named else last
        position = m.end()
        out.append((last, m[1], m[2]))
    return out


def functions(reply: str, sources: dict[str, str], guess: bool = False) -> dict[str, str]:
    """Small models often write the whole function again. If only one function has that name, it is as good.

    guess: with several of that name, take the one that looks clearly more like the new one.
    """
    changed: dict[str, str] = {}
    for code in FENCE.findall(reply):
        try:
            tree = ast.parse(textwrap.dedent(code))
        except (SyntaxError, ValueError):
            continue
        lines = textwrap.dedent(code).split("\n")
        for new in _defs(tree):
            homes = [(f, old) for f, text in sources.items() for old in _defs(ast.parse(changed.get(f, text)))]
            homes = [(f, old) for f, old in homes if old.name == new.name]
            if len(homes) > 1 and guess:
                homes = _alike(homes, sources | changed, "\n".join(lines[new.lineno - 1 : new.end_lineno]))
            if len(homes) > 1:
                raise Rejected(f"there are {len(homes)} functions called {new.name}, so use a SEARCH/REPLACE block")
            if not homes:
                continue
            file, old = homes[0]
            text = changed.get(file, sources[file])
            newline = "\r\n" if "\r\n" in text else "\n"
            now = text.replace("\r\n", "\n").split("\n")
            piece = textwrap.dedent("\n".join(lines[new.lineno - 1 : new.end_lineno]))
            if ast.get_docstring(old) and not ast.get_docstring(new) and len(old.body) > 1:
                first, body = old.body[0], new.body[0]
                margin = " " * first.col_offset  # a line of the text can start before it, so dedent is not enough
                doc = "\n".join(x.removeprefix(margin) for x in now[first.lineno - 1 : first.end_lineno])
                head = piece.split("\n")
                at = body.lineno - new.lineno
                doc = textwrap.indent(doc, " " * (body.col_offset - new.col_offset))
                piece = "\n".join([*head[:at], *doc.split("\n"), *head[at:]]) if at else piece
            piece = textwrap.indent(piece, " " * old.col_offset)
            changed[file] = newline.join([*now[: old.lineno - 1], *piece.split("\n"), *now[old.end_lineno :]])
            try:
                ast.parse(changed[file])
            except (SyntaxError, ValueError) as e:
                raise Rejected(f"with the new {new.name}, {file} would not be valid Python: {e}") from e
    return changed


def _alike(homes: list, texts: dict[str, str], new: str) -> list:
    def like(home) -> float:
        file, old = home
        text = "\n".join(texts[file].splitlines()[old.lineno - 1 : old.end_lineno])
        return difflib.SequenceMatcher(None, text.split(), new.split(), autojunk=False).ratio()

    scored = sorted(((like(h), n) for n, h in enumerate(homes)), reverse=True)
    return [homes[scored[0][1]]] if scored[0][0] > scored[1][0] + 0.1 else homes


def _defs(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Functions and methods, but not the ones inside another function."""
    out = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            out.append(node)
        elif isinstance(node, ast.ClassDef):
            out += _defs(node)
    return out


def understand(
    reply: str,
    sources: dict[str, str],
    files: list[str],
    protected: Callable[[str], bool] = is_test,
    guess: bool = False,
) -> dict[str, str]:
    """The files that change with this answer, whichever of the two ways it uses."""
    if blocks := parse(reply, files):
        return apply(blocks, sources, protected)
    changed = functions(reply, sources, guess)
    if not changed:
        raise Rejected("there was no SEARCH/REPLACE block and no whole function of the project in the answer")
    return _checked(changed, sources)


def apply(
    blocks: list[tuple[str, str, str]], sources: dict[str, str], protected: Callable[[str], bool] = is_test
) -> dict[str, str]:
    """The files that change, with their new text."""
    changed: dict[str, str] = {}
    for name, old, new in blocks:
        name = _file(name, sources, protected)
        text = changed.get(name, sources[name])
        changed[name] = _replace(name, text, old, new)
    return _checked(changed, sources)


def _checked(changed: dict[str, str], sources: dict[str, str]) -> dict[str, str]:
    for name, text in changed.items():
        check(name, sources[name], text)
    changed = {n: t for n, t in changed.items() if t != sources[n]}
    if not changed:
        raise Rejected("the answer does not change anything")
    return changed


def check(name: str, before: str, after: str) -> None:
    try:
        ast.parse(after)
    except (SyntaxError, ValueError) as e:
        raise Rejected(f"{name} would not be valid Python: {e}") from e
    if set(LAZY.findall(after)) - set(LAZY.findall(before)):
        raise Rejected("a part of the function was left out with a comment. Write all of its lines")
    if set(CHEATS.findall(after)) - set(CHEATS.findall(before)):
        raise Rejected("the code can't look at the tests or stop the program")


def _file(name: str, sources: dict[str, str], protected: Callable[[str], bool]) -> str:
    name = name.removeprefix("./")
    found = [s for s in sources if s == name or s.endswith(f"/{name}")]
    if not found and ".." not in name:
        found = [s for s in sources if PurePosixPath(s).name == PurePosixPath(name).name]
    if len(found) != 1:
        raise Rejected(f"{name or 'the file'} is not one of the files of the project")
    path = PurePosixPath(found[0])
    if protected(found[0]) or path.name in ("conftest.py", "setup.py", "noxfile.py"):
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
