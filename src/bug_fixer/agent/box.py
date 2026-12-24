"""Runs the tests in a container that is thrown away each time.

The project is already inside the image. The files that the agent changed enter through a read-only folder and are
copied over it, so nothing that runs in there can touch the clone, its .git or anything else of the computer. The only
thing that comes back is a report, and it is read as data.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..sandbox import Run, SandboxError

MAX_REPORT = 200_000_000
UNITTEST = re.compile(r"^(.+?) \.\.\. (ok|FAIL|ERROR|skipped|expected failure)", re.MULTILINE)
INSTALL = """RUN pip install --no-cache-dir pytest \\
 && for f in requirements.txt requirements-dev.txt; do if [ -f $f ]; then pip install --no-cache-dir -r $f; fi; done \\
 && if [ -f pyproject.toml ] || [ -f setup.py ]; then pip install --no-cache-dir -e .; fi
"""


@dataclass(frozen=True)
class Image:
    """Where the project is inside the image and how its tests run."""

    name: str
    workdir: str = "/work"
    python: str = "python"
    prelude: str = ""  # code that runs before the tests of pytest, such as the settings of Django
    unittest: tuple[str, ...] = ()  # the command for the tests of the project, if it does not use pytest
    unittest_root: str = ""
    note: str = ""  # what the model needs to know to write a test for this project


def docker(*args: str, timeout: float = 60, **more) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, **more)
    except FileNotFoundError as e:
        raise SandboxError("Docker is not installed. The agent does not run code without it") from e
    except subprocess.TimeoutExpired as e:
        raise SandboxError(f"docker {args[0]} took more than {timeout:g} seconds") from e


def build(project: Path, base: str | None = None, python: str = "3.13") -> Image:
    """An image with the project. Here there is network, because its libraries have to be installed."""
    start = f"FROM {base}\n" if base else f"FROM python:{python}-slim\n"
    file = f"{start}WORKDIR /work\nCOPY . /work\n{'' if base else INSTALL}"
    tag = f"bug-fixer-{uuid.uuid4().hex[:12]}"
    done = docker("build", "-q", "-t", tag, "-f", "-", str(project), input=file.encode(), timeout=1800)
    if done.returncode:
        raise SandboxError(f"the image could not be built: {done.stderr.decode('utf-8', 'replace').strip()[-1500:]}")
    return Image(tag)


class Box:
    def __init__(self, image: Image, timeout: float = 120, memory: str = "3g"):
        self.image, self.timeout, self.memory = image, timeout, memory

    def tests(self, changes: dict[str, str], paths: Iterable[str] = (), trace: bool = False, timeout: float = 0) -> Run:
        """Runs these tests, or all of them, with these files changed."""
        paths = sorted(paths)
        if self.image.unittest and not trace:
            return self._unittest(changes, paths, timeout)
        return self.pytest(changes, paths, trace, timeout)

    def pytest(self, changes: dict[str, str], paths: list[str], trace: bool = False, timeout: float = 0) -> Run:
        plugins = ["-p", "bug_fixer_prelude", "-p", "bug_fixer_tracer", "-p", "no:cacheprovider"]
        command = ["-m", "pytest", *plugins, "-q", "--tb=short", "-o", "addopts=", *paths]
        code, text, report = self._run(changes, command, trace, timeout)
        if code is None:
            return Run(timed_out=True, output=text)
        if "No module named pytest" in text:
            raise SandboxError(f"{self.image.name} does not have pytest")
        if not report:
            return Run(output=text[-4000:])
        return Run(report["tests"], report["errors"], report["imported"], output=text[-4000:])

    def _unittest(self, changes: dict[str, str], paths: list[str], timeout: float) -> Run:
        root = f"{self.image.unittest_root}/" if self.image.unittest_root else ""
        labels = [p.removeprefix(root).removesuffix(".py").replace("/", ".") for p in paths]
        code, text, _ = self._run(changes, [*self.image.unittest, *labels], False, timeout)
        if code is None:
            return Run(timed_out=True, output=text)
        kinds = {"ok": "passed", "FAIL": "failed", "ERROR": "error"}
        found = {name.strip(): kinds.get(how, "skipped") for name, how in UNITTEST.findall(text)}
        tests = {name: {"outcome": how, "text": _block(text, name)} for name, how in found.items()}
        return Run(tests, output=text[-4000:])

    def _run(self, changes: dict[str, str], command: list[str], trace: bool, timeout: float):
        """The exit code (None if it never ended), what it printed and the report."""
        limit = (timeout or self.timeout) * (3 if trace else 1)
        with tempfile.TemporaryDirectory(prefix="bug-fixer-", ignore_cleanup_errors=True) as temporary:
            folder = Path(temporary).resolve()
            box, out = folder / "box", folder / "out"
            (box / "changes").mkdir(parents=True)
            out.mkdir()
            folder.chmod(0o755)
            out.chmod(0o777)  # root inside the container has no privileges over the files of others
            tracer = Path(__file__).parent.parent / "tracer.py"
            shutil.copyfile(tracer, box / "bug_fixer_tracer.py")
            (box / "bug_fixer_prelude.py").write_text(self.image.prelude, "utf-8")
            for name, text in changes.items():
                path = box / "changes" / PurePosixPath(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
            name = f"bug-fixer-{uuid.uuid4().hex[:12]}"
            code, text = self._container(name, box, out, command, trace, limit)
            report = out / "report.json"
            data = None
            if not report.is_symlink() and report.is_file() and report.stat().st_size < MAX_REPORT:
                try:
                    data = json.loads(report.read_text("utf-8"))
                except ValueError:
                    pass
        return code, text, data

    def _container(self, name: str, box: Path, out: Path, command: list[str], trace: bool, limit: float):
        w = self.image.workdir
        env = {"HOME": "/tmp", "PYTHONPATH": f"/box:{w}/src:{w}", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8"}
        env |= {"PYTHONDONTWRITEBYTECODE": "1", "BUG_FIXER_ROOT": w, "BUG_FIXER_OUT": "/out/report.json"}
        env |= {"BUG_FIXER_TRACE": "1" if trace else "0"}
        options = ["--network=none", f"--memory={self.memory}", f"--memory-swap={self.memory}", "--pids-limit=512"]
        options += ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=0", "--tmpfs=/tmp:exec"]
        options += [
            f"--mount=type=bind,source={box},target=/box,readonly",
            f"--mount=type=bind,source={out},target=/out",
        ]
        script = 'cp -r /box/changes/. "$BUG_FIXER_ROOT"/ && cd "$BUG_FIXER_ROOT" && exec "$@"'
        full = ["run", "--rm", "--init", "--name", name, *options, *(f"--env={k}={v}" for k, v in env.items())]
        full += ["--entrypoint=sh", self.image.name, "-c", script, "sh", self.image.python, *command]
        start = time.perf_counter()
        # The output goes to a file: with a pipe, something that prints without end would fill the memory of this side.
        with tempfile.TemporaryFile() as printed:
            try:
                process = subprocess.Popen(
                    ["docker", *full], stdin=subprocess.DEVNULL, stdout=printed, stderr=subprocess.STDOUT
                )
            except FileNotFoundError as e:
                raise SandboxError("Docker is not installed. The agent does not run code without it") from e
            try:
                while process.poll() is None:
                    too_long = time.perf_counter() - start > limit
                    if too_long or printed.seek(0, 2) > MAX_REPORT:
                        why = f"more than {limit:g} seconds" if too_long else "too much output"
                        return None, f"the tests were stopped: {why}"
                    time.sleep(0.1)
            finally:
                if process.poll() is None:
                    docker("kill", name)
                    process.wait(30)
            printed.seek(0)
            text = printed.read().decode("utf-8", "replace")
        if process.returncode == 125:
            raise SandboxError(f"Docker could not run {self.image.name}: {text.strip()[-500:]}")
        return process.returncode, text


def _block(text: str, name: str) -> str:
    """The part of the output of unittest that explains this failure."""
    at = max(text.find(f"FAIL: {name}"), text.find(f"ERROR: {name}"))
    return text[at:].split("=" * 60)[0][-3000:] if at >= 0 else ""
