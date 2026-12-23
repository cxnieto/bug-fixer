"""The loop: see it fail, find where, try changes on the copy, and accept one only if it passes all the tests."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .locate import Place, is_test, places
from .patch import Rejected, diff, understand
from .sandbox import Run, Sandbox, SandboxError, read_code, write_code
from .search import candidates

Ask = Callable[[list[dict]], str]
SYSTEM = """You fix bugs in Python. You get a test that fails and the code that it runs. The tests are right.
Say in one or two short sentences what is wrong. Then write the whole function again, corrected, in a ```python block.
Change as little as possible, and fix the general problem, not only the case of the test."""
BLOCKS = """If the change is not inside one function, write the file and the lines like this:

{file}
<<<<<<< SEARCH
{line}
=======
{line}
>>>>>>> REPLACE"""
MORE = "There is more code than what is here. To see a function, reply only with READ, the file and the name"


@dataclass
class Attempt:
    how: str
    change: str
    problem: str = ""


@dataclass
class Result:
    status: str  # fixed, not_fixed or not_reproduced
    message: str
    how: str = ""
    diff: str = ""
    files: dict[str, str] = field(default_factory=dict)
    failing: list[str] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    tried: int = 0
    seconds: float = 0


class Fixer:
    def __init__(
        self,
        project: Path,
        ask: Ask | None = None,
        search: bool = True,
        tests: list[str] | None = None,
        changes: int = 300,
        answers: int = 5,
        timeout: float = 60,
        docker: str | None = None,
        python: str | None = None,
        locate: bool = True,
        log: Callable[[str], None] = lambda text: None,
    ):
        self.project, self.ask, self.search, self.wanted = project, ask, search, tests or []
        self.changes, self.answers, self.locate, self.log = changes, answers, locate, log
        self.options = {"timeout": timeout, "docker": docker, "python": python}

    def fix(self) -> Result:
        start = time.perf_counter()
        with Sandbox(self.project, **self.options) as box:
            result = self._fix(box)
        result.seconds = time.perf_counter() - start
        return result

    def _fix(self, box: Sandbox) -> Result:
        self.log("Running the tests as they are")
        first = box.run(trace=True)
        if problem := _broken(first):
            return Result("not_reproduced", problem)
        started = time.perf_counter()
        second = box.run()
        box.timeout = min(box.timeout, max(5.0, 10 * (time.perf_counter() - started)))
        flaky = first.failed ^ second.failed
        goal = (first.failed & second.failed) - flaky
        if self.wanted:
            unknown = [w for w in self.wanted if not any(_matches(t, w) for t in first.tests)]
            if unknown:
                return Result("not_reproduced", f"there is no test called {', '.join(unknown)}")
            goal = {t for t in goal if any(_matches(t, w) for w in self.wanted)}
        if not goal:
            extra = f" These change from one run to the next: {', '.join(sorted(flaky))}." if flaky else ""
            return Result("not_reproduced", f"No test fails, so there is nothing to fix.{extra}")
        self.goal, self.must_pass = goal, (first.passed & second.passed) - flaky
        self.box = box
        self.sources = self._sources(box)
        wanted = Run({n: t for n, t in first.tests.items() if n in goal or n in first.passed}, imported=first.imported)
        found = places(wanted, self.sources)
        result = Result("not_fixed", "", failing=sorted(goal), places=found)
        if not found:
            result.message = "The test fails without running any code of the project."
            return result
        self.log(f"{len(goal)} tests fail. The most suspicious place is {found[0].file}:{found[0].lines[0][0]}")
        for name, step in (("search", self._by_search), ("model", self._by_model)):
            if (name == "search" and not self.search) or (name == "model" and self.ask is None):
                continue
            files = step(result, found, first)
            if files and self._holds(files):
                result.status, result.how, result.files = "fixed", name, files
                result.diff = diff(self.sources, files)
                result.message = f"All the tests that failed pass now, and the {len(self.must_pass)} others still do."
                return result
        result.message = f"No change passed all the tests. {result.tried} were tried."
        return result

    @staticmethod
    def _sources(box: Sandbox) -> dict[str, str]:
        out = {}
        for path in sorted(box.root.rglob("*.py")):
            name = path.relative_to(box.root).as_posix()
            if not is_test(name):
                try:
                    out[name] = box.read(name)
                except UnicodeDecodeError:
                    continue
        return out

    def _try(self, files: dict[str, str]) -> tuple[bool, str]:
        """Runs the failing tests and then all of them, twice, with these files. Always leaves the copy as it was."""
        try:
            for name, text in files.items():
                self.box.write(name, text)
            quick = self.box.run(self.goal, stop_first=True)
            if not quick.passed >= self.goal:
                return False, self._why(quick)
            for _ in range(2):
                full = self.box.run()
                if not full.passed >= self.goal | self.must_pass:
                    lost = sorted((self.goal | self.must_pass) - full.passed)
                    return False, "It breaks tests that passed before.\n" + self._why(full, lost)
            return True, ""
        finally:
            for name in files:
                self.box.write(name, self.sources[name])

    def _holds(self, files: dict[str, str]) -> bool:
        """The last word is of a new copy, where no try before could have left anything behind."""
        with Sandbox(self.project, **self.options) as clean:
            for name, text in files.items():
                clean.write(name, text)
            return clean.run().passed >= self.goal | self.must_pass

    @staticmethod
    def _why(run: Run, only: list[str] | None = None) -> str:
        if run.timed_out:
            return f"The tests never end: {run.output}."
        if run.errors:
            return f"The code can't be imported:\n{run.errors[0]['text'][-1500:]}"
        bad = [n for n in (only or sorted(run.failed)) if n in run.failed]
        return f"{bad[0]} fails:\n{run.tests[bad[0]]['text'][-1500:]}" if bad else run.output[-1500:]

    def _by_search(self, result: Result, found: list[Place], first: Run) -> dict[str, str] | None:
        self.log(f"Trying small changes, {self.changes} at most")
        for n, edit in enumerate(candidates(found, self.sources)):
            if n == self.changes:
                break
            result.tried += 1
            if self._try({edit.file: edit.text})[0]:
                result.attempts.append(Attempt("search", str(edit)))
                return {edit.file: edit.text}
        return None

    def _by_model(self, result: Result, found: list[Place], first: Run) -> dict[str, str] | None:
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": self._context(found, first)}]
        reads = 0
        n = 0
        while n < self.answers:
            self.log(f"Asking the model, answer {n + 1} of {self.answers}")
            reply = self.ask(messages)
            messages.append({"role": "assistant", "content": reply})
            if reply.strip().startswith("READ ") and reads < 3:
                reads += 1
                messages.append({"role": "user", "content": self._read(reply.strip().splitlines()[0][5:])})
                continue
            n += 1
            attempt = Attempt("model", reply)
            result.attempts.append(attempt)
            result.tried += 1
            try:
                files = understand(reply, self.sources, sorted({p.file for p in found}))
                good, attempt.problem = self._try(files)
                if good:
                    return files
            except Rejected as e:
                attempt.problem = str(e)
            messages.append(
                {
                    "role": "user",
                    "content": f"It is not fixed. {attempt.problem}\n\nThe files are as at the start. Try again.",
                }
            )
            messages = messages[:2] + messages[-4:]
        return None

    def _context(self, found: list[Place], first: Run, budget: int = 9000) -> str:
        name = min(self.goal, key=lambda t: len(first.tests[t].get("lines", {})))
        parts = [f"This test fails: {name}\n\n{first.tests[name]['text'][-2500:]}"]
        if test := self._test_source(name):
            parts.append(f"The test:\n```python\n{test}\n```")
        if len(self.goal) > 1:
            parts.append(f"These also fail: {', '.join(sorted(self.goal - {name})[:8])}")
        if self.locate:
            parts.append("The code that it runs, from most to least suspicious:")
            for p in found:
                lines = self.sources[p.file].splitlines()
                numbers = range(p.start, p.end + 1) if p.name else sorted(n for n, _ in p.lines)
                piece = "\n".join(lines[n - 1] for n in numbers)
                parts.append(f"{p.file}\n```python\n{piece}\n```")
                budget -= len(piece)
                if budget < 0:
                    parts.append(MORE)
                    break
        else:
            parts.append("The files of the project:")
            for file in sorted(self.sources):
                parts.append(f"{file}\n```python\n{self.sources[file]}\n```")
        top = found[0]
        line = self.sources[top.file].splitlines()[top.lines[0][0] - 1]
        return "\n\n".join([*parts, BLOCKS.format(file=top.file, line=line)])

    def _test_source(self, name: str) -> str:
        import ast

        file, *path = name.split("::")
        try:
            text = self.box.read(file)
            node: ast.AST = ast.parse(text)
            for part in path:
                part = part.split("[")[0]
                node = next(n for n in ast.iter_child_nodes(node) if getattr(n, "name", None) == part)
            return "\n".join(text.splitlines()[node.lineno - 1 : node.end_lineno])[:3000]
        except (OSError, SyntaxError, StopIteration, UnicodeDecodeError):
            return ""

    def _read(self, request: str) -> str:
        from .locate import _functions, ast

        file, _, wanted = request.strip().partition(" ")
        if file not in self.sources:
            return f"There is no {file}. The files are: {', '.join(sorted(self.sources))}"
        text = self.sources[file]
        if not wanted:
            return f"```python\n{text[:6000]}\n```"
        for name, start, end in _functions(ast.parse(text)):
            if name == wanted or name.endswith(f".{wanted}"):
                return "```python\n" + "\n".join(text.splitlines()[start - 1 : end]) + "\n```"
        return f"There is no {wanted} in {file}"


def _matches(test: str, wanted: str) -> bool:
    return test == wanted or test.startswith((f"{wanted}::", f"{wanted}["))


def _broken(run: Run) -> str:
    if run.timed_out:
        return f"The tests could not be used: {run.output}"
    if run.errors:
        where, text = run.errors[0]["where"], run.errors[0]["text"][-1500:]
        return f"{where} can't be loaded, so there is nothing to compare:\n{text}"
    if not run.tests:
        return f"pytest did not find or run any test:\n{run.output[-1500:]}"
    if not any(t.get("lines") for t in run.tests.values()):
        return "The tests do not run the code of this folder. Is another version of the project installed?"
    return ""


def write(project: Path, result: Result) -> None:
    """Puts the fix in the real project, only if its files are still the ones that were read."""
    current = {n: read_code(project / n) for n in result.files}
    if diff(current, result.files) != result.diff:
        raise SandboxError("the files changed while the fix was being searched, so nothing was written")
    for name, text in result.files.items():
        write_code(project / name, text)
