"""A copy of the project where its tests can run without touching the original.

The code of the project runs, so this is as safe as the way it is isolated. With Docker it has no network, no access
to your files and limits of memory and processes. Without Docker it runs as a normal process on a copy: without your
environment variables, with limits of time and memory (on macOS only of time) and, on Linux if the system allows it,
without network.
"""

from __future__ import annotations

import codecs
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

SKIP = {".git", ".hg", ".venv", "venv", "env", "node_modules", "__pycache__", ".tox", ".nox", ".pytest_cache"}
SKIP |= {".mypy_cache", ".ruff_cache", "dist", "build", ".env", ".idea", ".vscode"}
MAX_PROJECT = 300_000_000
KEEP_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "TZ")
MEMORY = 2 * 1024**3


class SandboxError(Exception):
    pass


def new_folder() -> Path:
    """A temporary folder that Docker Desktop can also open.

    On Windows, new versions of Python leave these folders only for their owner. From a terminal of administrator the
    owner is not the user, and Docker Desktop, that runs as the user, gets "Access is denied".
    """
    folder = Path(tempfile.mkdtemp(prefix="bug-fixer-")).resolve()
    if os.name == "nt":
        user = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
        done = subprocess.run(["icacls", str(folder), "/grant", f"{user}:(OI)(CI)F"], capture_output=True, text=True)
        if done.returncode:
            raise SandboxError(f"the temporary folder could not be shared with {user}: {done.stdout or done.stderr}")
    return folder


def read_code(path: Path) -> str:
    return path.read_bytes().removeprefix(codecs.BOM_UTF8).decode("utf-8")


def write_code(path: Path, text: str) -> None:
    """Keeps the mark that some Windows editors put at the start of the file, if it was there."""
    mark = codecs.BOM_UTF8 if path.read_bytes().startswith(codecs.BOM_UTF8) else b""
    path.write_bytes(mark + text.encode("utf-8"))


def python_of(project: Path) -> str:
    """The virtual environment of the project, if it has one, because its libraries are there."""
    for name in (".venv", "venv"):
        for path in (project / name / "bin" / "python", project / name / "Scripts" / "python.exe"):
            if path.exists():
                return str(path)
    return sys.executable


@dataclass
class Run:
    tests: dict[str, dict] = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)
    imported: dict[str, list[int]] = field(default_factory=dict)
    timed_out: bool = False
    output: str = ""

    def named(self, *outcomes: str) -> set[str]:
        return {name for name, t in self.tests.items() if t["outcome"] in outcomes}

    @property
    def failed(self) -> set[str]:
        return self.named("failed", "error")

    @property
    def passed(self) -> set[str]:
        return self.named("passed")


@cache
def _without_network() -> list[str]:
    tool = shutil.which("unshare")
    if not tool:
        return []
    command = [tool, "--map-root-user", "--net"]
    works = subprocess.run([*command, "true"], capture_output=True).returncode == 0
    return command if works else []


def _limits() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


class Sandbox:
    def __init__(self, project: Path, timeout: float = 60, docker: str | None = None, python: str | None = None):
        self.python = python or python_of(project)
        self.project, self.timeout, self.docker = project.resolve(), timeout, docker
        if not self.project.is_dir():
            raise SandboxError(f"{project} is not a folder")
        self._folder = new_folder()
        self.root = self._folder / "project"
        self._copy()
        (self._folder / "home").mkdir()
        shutil.copyfile(Path(__file__).with_name("tracer.py"), self._folder / "bug_fixer_tracer.py")

    def _copy(self) -> None:
        size = 0

        def ignore(folder: str, names: list[str]) -> set[str]:
            nonlocal size
            out = {n for n in names if n in SKIP or n.endswith((".egg-info", ".pyc"))}
            for n in set(names) - out:
                path = Path(folder) / n
                if path.is_symlink() and not path.resolve().is_relative_to(self.project):
                    out.add(n)
                elif path.is_file():
                    size += path.stat().st_size
            if size > MAX_PROJECT:
                raise SandboxError("the project is too big, point to the folder that has the code and its tests")
            return out

        try:
            shutil.copytree(self.project, self.root, ignore=ignore)
        except shutil.Error as e:
            raise SandboxError(f"some files could not be copied: {e.args[0][0][-1]}") from e

    def _environment(self) -> dict[str, str]:
        env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
        home = str(self._folder / "home")
        paths = [str(self._folder), str(self.root / "src"), str(self.root)]
        return env | {
            "HOME": home,
            "USERPROFILE": home,
            "TEMP": home,
            "TMP": home,
            "PYTHONPATH": os.pathsep.join(paths),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "PYTHONIOENCODING": "utf-8",
            "BUG_FIXER_ROOT": str(self.root),
        }

    def run(self, tests: Iterable[str] = (), trace: bool = False, stop_first: bool = False) -> Run:
        out = self._folder / "report.json"
        out.unlink(missing_ok=True)
        extra = {"BUG_FIXER_OUT": str(out), "BUG_FIXER_TRACE": "1" if trace else "0"}
        pytest = [
            "-m",
            "pytest",
            "-p",
            "bug_fixer_tracer",
            "-p",
            "no:cacheprovider",
            "-q",
            "--tb=short",
            "--no-header",
            "-o",
            "addopts=",
        ]
        pytest += ["-x"] if stop_first else []
        pytest += sorted(tests)
        if self.docker:
            command, env, options = self._docker(pytest, extra), None, {}
        else:
            command, env = [*_without_network(), self.python, *pytest], self._environment() | extra
            options = {"preexec_fn": _limits} if sys.platform == "linux" else {}
        options |= {"start_new_session": True} if os.name == "posix" else {}
        timeout = self.timeout * (3 if trace else 1)
        process = subprocess.Popen(
            command,
            cwd=self.root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **options,
        )
        job = None
        try:
            if os.name == "nt":
                from .windows import Job

                job = Job(int(process._handle), MEMORY)
            text = process.communicate(timeout=timeout)[0].decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return Run(timed_out=True, output=f"the tests took more than {timeout:g} seconds")
        finally:
            self._end(process, job)
        if process.returncode and "No module named pytest" in text:
            raise SandboxError(f"{self.docker or self.python} does not have pytest")
        if process.returncode in (125, 126, 127) and self.docker:
            raise SandboxError(f"Docker could not run {self.docker}: {text.strip()[-500:]}")
        try:
            data = json.loads(out.read_text("utf-8"))
        except (OSError, ValueError):
            return Run(output=text[-4000:])
        return Run(data["tests"], data["errors"], data["imported"], output=text[-4000:])

    @staticmethod
    def _end(process: subprocess.Popen, job) -> None:
        """Ends the tests and everything that they started, also when they finish well and leave something running."""
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif job:
            job.close()
        else:
            process.kill()
        process.communicate()

    def _docker(self, pytest: list[str], extra: dict[str, str]) -> list[str]:
        env = {"HOME": "/box/home", "PYTHONPATH": "/box:/box/project/src:/box/project", "PYTHONHASHSEED": "0"}
        env |= {"PYTHONDONTWRITEBYTECODE": "1", "BUG_FIXER_ROOT": "/box/project", "BUG_FIXER_OUT": "/box/report.json"}
        env["BUG_FIXER_TRACE"] = extra["BUG_FIXER_TRACE"]
        user = ["--user", f"{os.getuid()}:{os.getgid()}"] if os.name == "posix" else []
        options = ["--network=none", "--memory=2g", "--pids-limit=256", "--cap-drop=ALL", "--read-only", "--tmpfs=/tmp"]
        options += ["--security-opt=no-new-privileges", f"--stop-timeout={int(self.timeout)}"]
        variables = [f"--env={k}={v}" for k, v in env.items()]
        inside = ["timeout", "-s", "KILL", str(int(self.timeout * 3)), "python", *pytest]
        return [
            *("docker", "run", "--rm", "--init", *options, *user, *variables),
            *(f"--volume={self._folder}:/box", "--workdir=/box/project", self.docker, *inside),
        ]

    def read(self, name: str) -> str:
        return read_code(self.root / name)

    def write(self, name: str, text: str) -> None:
        write_code(self.root / name, text)

    def close(self) -> None:
        shutil.rmtree(self._folder, ignore_errors=True)

    def __enter__(self) -> Sandbox:
        return self

    def __exit__(self, *_) -> None:
        self.close()
