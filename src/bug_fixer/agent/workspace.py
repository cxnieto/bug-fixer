"""The code of the project as text: find, read and rank. The files on disk never change; the edits live in memory."""

from __future__ import annotations

import ast
import math
import re
from collections import Counter
from functools import cached_property
from pathlib import Path, PurePosixPath

from ..locate import _functions, is_test
from ..sandbox import read_code

SKIP = {".git", ".tox", ".nox", ".venv", "venv", "node_modules", "__pycache__", ".eggs", "site-packages"}
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
COMMON = set("the a an is are was be to of in on for and or not it this that with as if i we you can".split())
MAX_FILE = 1_000_000


def words(text: str) -> list[str]:
    """get_userName counts as itself and as get, user and name."""
    out = []
    for word in WORD.findall(text):
        whole = word.lower()
        parts = [p.lower() for p in PART.findall(word)]
        out += [w for w in dict.fromkeys([whole, *parts]) if len(w) > 1 and w not in COMMON]
    return out


def rank(query: str, texts: dict, k1: float = 1.5, b: float = 0.75) -> list[tuple[float, object]]:
    """BM25, from the best to the worst."""
    counts = {key: Counter(words(text)) for key, text in texts.items()}
    sizes = {key: sum(c.values()) for key, c in counts.items()}
    average = (sum(sizes.values()) / len(sizes) if sizes else 0) or 1
    seen = Counter(w for c in counts.values() for w in c)
    wanted = Counter(words(query))
    out = []
    for key, c in counts.items():
        score = 0.0
        for w, times in wanted.items():
            if n := c.get(w):
                rare = math.log(1 + (len(counts) - seen[w] + 0.5) / (seen[w] + 0.5))
                score += min(times, 3) * rare * n * (k1 + 1) / (n + k1 * (1 - b + b * sizes[key] / average))
        if score:
            out.append((score, key))
    return sorted(out, key=lambda x: (-x[0], str(x[1])))


class Workspace:
    def __init__(self, root: Path):
        self.root = root.resolve()

    @cached_property
    def files(self) -> dict[str, str]:
        out = {}
        for path in sorted(self.root.rglob("*.py")):
            name = path.relative_to(self.root)
            if SKIP & set(name.parts) or not path.resolve().is_relative_to(self.root):
                continue
            if path.is_file() and path.stat().st_size < MAX_FILE:
                try:
                    out[name.as_posix()] = read_code(path)
                except UnicodeDecodeError:
                    continue
        return out

    @cached_property
    def _test_folders(self) -> set[str]:
        """Folders with real tests. django/test and sympy/testing have the name, but they are part of the product."""
        out = set()
        for name in self.files:
            path = PurePosixPath(name)
            if path.name.startswith("test_") or path.stem.endswith("_test") or path.name in ("tests.py", "test.py"):
                out |= {p.as_posix() for p in path.parents}
        return out

    def is_test(self, name: str) -> bool:
        path = PurePosixPath(name)
        if not is_test(name):
            return path.name in ("tests.py", "conftest.py")
        if path.name.startswith("test_") or path.stem.endswith("_test"):
            return True
        named = [p for p in path.parents if p.name.lower() in ("test", "tests", "testing")]
        return any(p.as_posix() in self._test_folders for p in named)

    @cached_property
    def code(self) -> dict[str, str]:
        return {n: t for n, t in self.files.items() if not self.is_test(n)}

    @cached_property
    def tests(self) -> list[str]:
        """The files that a test runner would take, not their helpers."""
        return [n for n in self.files if self.is_test(n) and PurePosixPath(n).name != "conftest.py" and _runs(n)]

    def find(self, text: str) -> str | None:
        """The file that the model means, if there is no doubt."""
        name = text.strip().strip("`'\"").replace("\\", "/").removeprefix("./").removeprefix("/testbed/").strip("/")
        if name in self.files:
            return name
        ends = [f for f in self.files if f.endswith(f"/{name}")] or [f for f in self.files if name.endswith(f"/{f}")]
        return ends[0] if len(ends) == 1 else None

    def search(self, text: str, limit: int = 25) -> str:
        """Lines with this text. If there are none, with its rarest name: models search for a.b.c or for two words."""
        if (found := self._lines_with(text, limit)) or not text.strip():
            return found or "The text to search is empty."
        many = {w: sum(w in t for t in self.files.values()) for w in dict.fromkeys(WORD.findall(text)) if len(w) > 2}
        if names := [w for w, n in many.items() if n]:
            best = min(names, key=lambda w: (many[w], -len(w)))
            return f"No line has {text!r}, but there are lines with {best}:\n{self._lines_with(best, limit)}"
        near = [name for _, name in rank(text, self.code)[:5]]
        return f"No line has {text!r}. The closest files are: {', '.join(near) or 'none'}"

    def _lines_with(self, text: str, limit: int) -> str:
        """Definitions go first, then the code, and the tests at the end."""
        low, found = text.lower(), []
        if not low.strip():
            return ""
        define = re.compile(rf"^\s*(?:class|def|async def)\s+{re.escape(text)}\b")
        for name, content in self.files.items():
            if low not in content.lower():
                continue
            for n, line in enumerate(content.splitlines(), 1):
                if low in line.lower():
                    order = 0 if define.match(line) else 2 if self.is_test(name) else 1
                    found.append((order, name, n, line.strip()[:160]))
        found.sort(key=lambda x: x[0])
        lines = [f"{name}:{n}: {line}" for _, name, n, line in found[:limit]]
        more = len(found) - limit
        return "\n".join(lines + ([f"... and {more} more lines. Search for something more exact."] if more > 0 else []))

    def read(self, name: str, what: str = "", limit: int = 5000) -> str:
        """Lines a-b, a function or class, or the outline of the file if it is long."""
        text = self.files[name]
        lines = text.splitlines()
        if match := re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", what):
            start = max(1, int(match[1]))
            return self.lines(name, start, int(match[2] or start + 60), limit)
        if what:
            for found, start, end in self.outline(name):
                if found == what or found.endswith(f".{what}") or what.endswith(f".{found}"):
                    return self.lines(name, start, end, limit)
            return f"There is no {what} in {name}. It has: {self._names(name)}"
        if len(text) <= limit:
            return self.lines(name, 1, len(lines), limit)
        return f"{name} has {len(lines)} lines. Read a part of it: {self._names(name)}"

    def lines(self, name: str, start: int, end: int, limit: int = 5000) -> str:
        """Without numbers on each line, because small models copy them into their edits."""
        text = self.files[name].splitlines()[start - 1 : end]
        out, size = [], 0
        for line in text:
            size += len(line) + 1
            if size > limit:
                break
            out.append(line)
        last = start + len(out) - 1
        cut = f"\n(cut here, go on with READ {name} {last + 1}-{end})" if len(out) < len(text) else ""
        return f"{name}, lines {start} to {last}:\n```python\n" + "\n".join(out) + f"\n```{cut}"

    def _names(self, name: str) -> str:
        names = [f"{n} ({a}-{b})" for n, a, b in self.outline(name)]
        return ", ".join(names[:60]) + (", ..." if len(names) > 60 else "") or "no functions"

    def outline(self, name: str) -> list[tuple[str, int, int]]:
        """Classes and functions with their lines."""
        try:
            tree = ast.parse(self.files[name])
        except (SyntaxError, ValueError):
            return []
        classes = [(n.name, n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
        return sorted([*classes, *_functions(tree)], key=lambda x: (x[1], -x[2]))

    def functions(self, names: list[str]) -> dict[tuple[str, str, int, int], str]:
        out = {}
        for name in names:
            lines = self.files[name].splitlines()
            try:
                tree = ast.parse(self.files[name])
            except (SyntaxError, ValueError):
                continue
            for function, start, end in _functions(tree):
                out[name, function, start, end] = f"{name} {function}\n" + "\n".join(lines[start - 1 : end])
        return out

    def closest(self, query: str, files: int = 10) -> list[tuple[str, str, int, int]]:
        """The functions that look most like the text of the issue, inside the files that look most like it."""
        names = [name for _, name in rank(query, {n: f"{n}\n{t}" for n, t in self.code.items()})[:files]]
        named = set(WORD.findall(query))
        scored = rank(query, self.functions(names))
        return [k for _, k in sorted(scored, key=lambda x: -x[0] * (1.5 if x[1][1].split(".")[-1] in named else 1))]

    @cached_property
    def packages(self) -> list[str]:
        """What this project gives to import."""
        tops = [PurePosixPath(n).parent for n in self.code if n.endswith("/__init__.py")]
        tops = [p for p in tops if p.parent.as_posix() in (".", "src", "lib")]
        return sorted({p.name for p in tops if not p.name.startswith(("test", "doc", "example", "bench"))})[:8]

    def about(self) -> str:
        """Small models take the code of the person who reports for the code of the project."""
        what = f" It is the code of {', '.join(self.packages)}." if self.packages else ""
        return f"The code inside the issue is of the person who reports it.{what} Only the project can be changed."

    def related_tests(self, changed: list[str], limit: int = 4) -> list[str]:
        """The test files closest to the changed ones: same name, then same folder, then those that name it."""
        out = []
        for name in changed:
            path = PurePosixPath(name)
            stem = path.stem if path.stem != "__init__" else path.parent.name
            package = ".".join([*(p for p in path.parts[:-1] if p not in ("src", "lib")), path.stem])
            package = package.removesuffix(".__init__")
            scored = []
            for test in self.tests:
                t = PurePosixPath(test)
                score = 6 * (t.stem.strip("_") in (f"test_{stem}".strip("_"), f"test_{stem.strip('_')}", stem))
                score += 4 * (stem in t.parts[:-1]) + 3 * (package in self.files[test]) + (stem in t.stem)
                score += len(set(path.parts[:-1]) & set(t.parts[:-1])) / 2
                if score >= 3:
                    scored.append((-score, len(self.files[test]), test))
            out += [t for *_, t in sorted(scored)[:limit]]
        return list(dict.fromkeys(out))[:limit]


def _runs(name: str) -> bool:
    path = PurePosixPath(name)
    return path.name.startswith("test_") or path.stem.endswith("_test") or path.name in ("tests.py", "test.py")
