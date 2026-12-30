"""Fixes without a model: small changes on the most suspicious lines, one by one, until the tests pass."""

from __future__ import annotations

import ast
import itertools
import re
from collections.abc import Iterator
from dataclasses import dataclass

from .locate import Place

COMPARE = {
    ast.Lt: ["<=", ">", ">="],
    ast.LtE: ["<", ">=", ">"],
    ast.Gt: [">=", "<", "<="],
    ast.GtE: [">", "<=", "<"],
    ast.Eq: ["!="],
    ast.NotEq: ["=="],
    ast.In: ["not in"],
    ast.NotIn: ["in"],
    ast.Is: ["is not"],
    ast.IsNot: ["is"],
}
BINARY = {
    ast.Add: ["-"],
    ast.Sub: ["+"],
    ast.Mult: ["/", "//"],
    ast.Div: ["*", "//"],
    ast.FloorDiv: ["/", "%"],
    ast.Mod: ["//"],
}
SWAP = {"min": "max", "max": "min", "any": "all", "all": "any", "floor": "ceil", "ceil": "floor"}
SWAP |= {"append": "extend", "extend": "append", "lstrip": "rstrip", "rstrip": "lstrip", "startswith": "endswith"}
SWAP |= {"endswith": "startswith", "find": "rfind", "rfind": "find", "lower": "upper", "upper": "lower"}


@dataclass(frozen=True)
class Edit:
    file: str
    line: int
    before: str
    after: str
    text: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: {self.before} → {self.after}"


class _Source:
    def __init__(self, text: str):
        self.data = text.encode()
        self.starts = [0, *itertools.accumulate(len(x) for x in self.data.splitlines(keepends=True))]

    def at(self, line: int, column: int) -> int:
        """ast counts columns in bytes, not in letters."""
        return self.starts[line - 1] + column

    def span(self, node: ast.AST) -> tuple[int, int]:
        return self.at(node.lineno, node.col_offset), self.at(node.end_lineno, node.end_col_offset)

    def get(self, node: ast.AST) -> str:
        a, b = self.span(node)
        return self.data[a:b].decode()

    def put(self, start: int, end: int, new: str) -> str:
        return (self.data[:start] + new.encode() + self.data[end:]).decode()


def edits(file: str, text: str, lines: set[int]) -> Iterator[Edit]:
    source = _Source(text)
    tree = ast.parse(text)
    names = _names_by_line(tree)
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) not in lines:
            continue
        for start, end, new in _changes(node, source, names):
            before = source.data[start:end].decode()
            if before == new:
                continue
            changed = source.put(start, end, new)
            try:
                ast.parse(changed)
            except (SyntaxError, ValueError):
                continue
            yield Edit(file, node.lineno, " ".join(before.split()), " ".join(new.split()), changed)


def _names_by_line(tree: ast.AST) -> dict[int, list[str]]:
    """The arguments and variables of the function around each line."""
    out: dict[int, list[str]] = {}
    for f in ast.walk(tree):
        if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef):
            names = [
                a.arg for a in [*f.args.posonlyargs, *f.args.args, *f.args.kwonlyargs] if a.arg not in ("self", "cls")
            ]
            names += [n.id for n in ast.walk(f) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
            for line in range(f.lineno, f.end_lineno + 1):
                out[line] = list(dict.fromkeys(names))
    return out


def _changes(node: ast.AST, source: _Source, names: dict[int, list[str]]) -> Iterator[tuple[int, int, str]]:
    match node:
        case ast.Compare(left=left, ops=[op], comparators=[right]):
            for new in COMPARE.get(type(op), []):
                yield from _operator(source, left, right, new)
        case ast.BinOp(left=left, op=op, right=right):
            for new in BINARY.get(type(op), []):
                yield from _operator(source, left, right, new)
            yield *source.span(node), source.get(left)
        case ast.AugAssign(target=target, op=op, value=value):
            start, end = source.span(target)[1], source.span(value)[0]
            yield start, end, " = "
            for new in BINARY.get(type(op), []):
                yield start, end, f" {new}= "
        case ast.BoolOp(op=op, values=[first, second]):
            for value in (first, second):
                yield *source.span(value), f"not ({source.get(value)})"
            start, end = source.span(first)[1], source.span(second)[0]
            old, new = ("and", "or") if isinstance(op, ast.And) else ("or", "and")
            yield start, end, source.data[start:end].decode().replace(old, new)
            yield *source.span(node), source.get(first)
            yield *source.span(node), source.get(second)
        case ast.UnaryOp(op=ast.Not() | ast.USub(), operand=operand):
            yield *source.span(node), source.get(operand)
        case ast.Constant(value=bool() as value):
            yield *source.span(node), str(not value)
        case ast.Constant(value=int() as value):
            for new in dict.fromkeys((value + 1, value - 1, 0, 1)):
                yield *source.span(node), str(new) if new >= 0 else f"({new})"
        case ast.If(test=test) | ast.While(test=test) | ast.IfExp(test=test):
            yield *source.span(test), f"not ({source.get(test)})"
        case ast.Slice(lower=lower, upper=upper, step=None):
            for bound in (lower, upper):
                if bound is not None:
                    for new in ("+ 1", "- 1"):
                        yield *source.span(bound), f"{source.get(bound)} {new}"
        case ast.Call(func=func, args=args, keywords=keywords):
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in SWAP:
                end = source.span(func)[1]
                yield end - len(name.encode()), end, SWAP[name]
            if name == "range" and args:
                for new in ("+ 1", "- 1"):
                    yield *source.span(args[-1]), f"{source.get(args[-1])} {new}"
            if len(args) == 2 and not any(isinstance(a, ast.Starred) for a in args):
                a, b = source.span(args[0]), source.span(args[1])
                middle = source.data[a[1] : b[0]].decode()
                yield a[0], b[1], f"{source.get(args[1])}{middle}{source.get(args[0])}"
            for k in keywords:
                if k.arg == "reverse":
                    yield *source.span(k.value), f"not ({source.get(k.value)})"
        case ast.Continue():
            yield *source.span(node), "break"
        case ast.Break():
            yield *source.span(node), "continue"
        case ast.Name(id=name, ctx=ast.Load()) if name in names.get(node.lineno, []):
            for other in names[node.lineno]:
                if other != name:
                    yield *source.span(node), other


def _operator(source: _Source, left: ast.AST, right: ast.AST, new: str) -> Iterator[tuple[int, int, str]]:
    """What is between the two sides, which can also have the parentheses that close one and open the other."""
    start, end = source.span(left)[1], source.span(right)[0]
    if found := re.fullmatch(rb"([\s)]*)([^\s()#\\]+(?: +(?:in|not))?)([\s(]*)", source.data[start:end]):
        a, b = start + found.start(2), start + found.end(2)
        tight = source.data[start:end] == found[2]
        yield a, b, f" {new} " if tight else new


def candidates(places: list[Place], sources: dict[str, str]) -> Iterator[Edit]:
    """From the most suspicious line to the least. Replacing one name with another gives many, so those go last."""
    by_score: dict[float, dict[str, set[int]]] = {}
    for p in places:
        for line, score in p.lines:
            by_score.setdefault(round(score, 6), {}).setdefault(p.file, set()).add(line)
    seen: set[tuple[str, str]] = set()
    names: list[Edit] = []
    for score in sorted(by_score, reverse=True):
        for file, lines in sorted(by_score[score].items()):
            for edit in edits(file, sources[file], lines):
                if (file, edit.text) in seen:
                    continue
                seen.add((file, edit.text))
                if edit.before.isidentifier() and edit.after.isidentifier() and edit.before not in SWAP:
                    names.append(edit)
                else:
                    yield edit
    yield from names
