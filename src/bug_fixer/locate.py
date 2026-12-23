"""Where the bug probably is: lines that the failing tests run and the others do not (Ochiai's formula)."""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from pathlib import PurePosixPath

from .sandbox import Run

IMPORTED = 0.5


@dataclass(frozen=True)
class Place:
    """A function, or the code of a file outside functions."""

    file: str
    name: str
    start: int
    end: int
    score: float
    lines: tuple[tuple[int, float], ...]


def is_test(name: str) -> bool:
    path = PurePosixPath(name)
    folders = {p.lower() for p in path.parts[:-1]}
    return bool(folders & {"test", "tests", "testing"}) or path.name.startswith("test_") or path.stem.endswith("_test")


def suspicion(run: Run) -> dict[tuple[str, int], float]:
    """What runs when a file is imported belongs to all the tests that use the file, so it is less suspicious."""
    failed, passed = run.failed, run.passed
    counts: dict[tuple[str, int], list[int]] = {}
    for name in failed | passed:
        for file, lines in run.tests[name].get("lines", {}).items():
            if file.endswith(".py") and not is_test(file) and PurePosixPath(file).name != "conftest.py":
                for line in lines:
                    counts.setdefault((file, line), [0, 0])[name in passed] += 1
    out = {}
    for where, (bad, good) in counts.items():
        if bad:
            out[where] = bad / math.sqrt(len(failed) * (bad + good))
    for file in {f for f, _ in out}:
        top = max(score for (f, _), score in out.items() if f == file)
        for line in run.imported.get(file, []):
            out.setdefault((file, line), top * IMPORTED)
    return out


def places(run: Run, sources: dict[str, str]) -> list[Place]:
    """Functions from most to least suspicious. With the same score, the smaller first: there is less to read."""
    scores = suspicion(run)
    out = []
    for file in {f for f, _ in scores}:
        try:
            tree = ast.parse(sources[file])
        except (SyntaxError, KeyError):
            continue
        functions = _functions(tree)
        silent = _headers(tree)
        inside: dict[tuple[str, int, int], list[tuple[int, float]]] = {}
        for (f, line), score in scores.items():
            if f == file and line not in silent:
                around = [x for x in functions if x[1] <= line <= x[2]]
                if around:
                    inside.setdefault(min(around, key=lambda x: x[2] - x[1]), []).append((line, score))
        for (name, start, end), lines in inside.items():
            lines.sort(key=lambda x: (-x[1], x[0]))
            out.append(Place(file, name, start, end, lines[0][1], tuple(lines)))
        outside = sorted(
            (n, s) for (f, n), s in scores.items() if f == file and n not in silent and not _inside(n, functions)
        )
        if outside:
            outside.sort(key=lambda x: (-x[1], x[0]))
            numbers = [n for n, _ in outside]
            out.append(Place(file, "", min(numbers), max(numbers), outside[0][1], tuple(outside)))
    return sorted(out, key=lambda p: (-p.score, p.end - p.start, p.file, p.start))


def _headers(tree: ast.AST) -> set[int]:
    """The first line of functions, classes and imports only says a name. With default values, it can have a bug."""
    out = set()
    for node in ast.walk(tree):
        decorators = [d.lineno for d in getattr(node, "decorator_list", [])]
        out |= set(decorators)
        if isinstance(node, ast.ClassDef | ast.Import | ast.ImportFrom):
            out.add(node.lineno)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if not node.args.defaults and not any(node.args.kw_defaults):
                out |= set(range(node.lineno, node.body[0].lineno))
    return out


def _inside(line: int, functions: list[tuple[str, int, int]]) -> bool:
    return any(start <= line <= end for _, start, end in functions)


def _functions(tree: ast.AST) -> list[tuple[str, int, int]]:
    out = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                name = f"{prefix}{child.name}"
                if not isinstance(child, ast.ClassDef):
                    start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                    out.append((name, start, child.end_lineno))
                walk(child, f"{name}.")
            else:
                walk(child, prefix)

    walk(tree, "")
    return out
