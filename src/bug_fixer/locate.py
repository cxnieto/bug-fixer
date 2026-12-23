"""Where the bug probably is: lines that the failing tests run and the others do not (Ochiai's formula)."""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from pathlib import PurePosixPath

from .sandbox import Run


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
        inside: dict[tuple[str, int, int], list[tuple[int, float]]] = {}
        for (f, line), score in scores.items():
            if f == file:
                around = [x for x in functions if x[1] <= line <= x[2]]
                if around:
                    inside.setdefault(min(around, key=lambda x: x[2] - x[1]), []).append((line, score))
        for (name, start, end), lines in inside.items():
            lines.sort(key=lambda x: (-x[1], x[0]))
            out.append(Place(file, name, start, end, lines[0][1], tuple(lines)))
        top = max(s for (f, _), s in scores.items() if f == file)
        if outside := _outside(tree):
            lines = tuple((n, top * 0.5) for n in outside)
            out.append(Place(file, "", outside[0], outside[-1], top * 0.5, lines))
    return sorted(out, key=lambda p: (-p.score, p.end - p.start, p.file, p.start))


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


def _outside(tree: ast.Module) -> list[int]:
    """Lines of constants and defaults. They run when the file is imported, so no test is seen running them."""
    out: list[int] = []
    for node in tree.body:
        body = node.body if isinstance(node, ast.ClassDef) else [node]
        out += [n.lineno for n in body if isinstance(n, ast.Assign | ast.AnnAssign | ast.AugAssign) and n.value]
    return out
