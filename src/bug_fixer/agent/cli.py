"""bug-fixer issue owner/repo#12, bug-fixer log RUN and bug-fixer pr RUN"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from ..llm import LLM, LLMError
from ..sandbox import SandboxError
from .box import Box, build, docker
from .issue import Issue, IssueError, load
from .journal import Budget, render
from .pull_request import PullRequestError, git, prepare, send
from .solve import Agent, Outcome
from .workspace import Workspace

RUNS = Path.home() / ".bug-fixer"


def _clone(source: str, folder: Path) -> str:
    """A clean copy with only what is committed. Returns its branch."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    local = Path(source).expanduser()
    if local.is_dir():
        source = str(local.resolve())
        if git(local, "status", "--porcelain"):
            print("There are changes without a commit in your project. They are not used.", file=sys.stderr)
    git(folder.parent, "clone", "-q", "-c", "core.autocrlf=false", "--no-hardlinks", "--", source, str(folder))
    if local.is_dir():
        try:
            git(folder, "remote", "set-url", "origin", git(local, "remote", "get-url", "origin"))
        except PullRequestError:
            pass
    return git(folder, "rev-parse", "--abbrev-ref", "HEAD")


def solve_issue(ns: argparse.Namespace) -> int:
    issue = load(ns.issue)
    source = ns.repo or (f"https://github.com/{issue.repo}.git" if issue.repo else "")
    if not source:
        raise IssueError("a local issue also needs --repo, with the folder or the address of the project")
    docker_works()
    name = f"{issue.repo.replace('/', '-') or 'local'}-{issue.number}-{time.strftime('%Y%m%d-%H%M%S')}"
    folder = (ns.out or RUNS / name).resolve()
    base = _clone(source, folder / "repo")
    print("Building the image of the project", file=sys.stderr)
    image = build(folder / "repo", ns.image, ns.python)
    try:
        out = Agent(
            issue,
            Workspace(folder / "repo"),
            Box(image, ns.timeout),
            LLM(timeout=1200),
            folder,
            Budget(ns.steps, ns.tokens, ns.minutes * 60, ns.useless, ns.dollars, *ns.price),
            suite="related" if ns.related else "all",
            suite_timeout=ns.suite_timeout,
            log=lambda text: print(text, file=sys.stderr, flush=True),
        ).solve()
    finally:
        docker("rmi", "-f", image.name)
    _show(folder, issue, out, base)
    return 0 if out.status == "verified" else 1


def _show(folder: Path, issue: Issue, out: Outcome, base: str) -> None:
    print(f"\n{out.status}: {out.reason or 'no change could be used'}")
    if out.diff:
        print(f"\n{out.diff}")
    print(f"Every decision: bug-fixer log {folder}")
    if out.status == "verified":
        print(f"The pull request is ready to read: {prepare(folder, issue, out, base)}")
        if issue.repo:
            print(f"Nothing was sent. To review it and open it: bug-fixer pr {folder}")


def docker_works() -> None:
    if docker("version", "--format", "{{.Server.Version}}").returncode:
        raise SandboxError("Docker is installed but it does not answer. Is Docker Desktop open?")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="bug-fixer")
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("issue", help="solve an issue and prepare its pull request")
    issue.add_argument("issue", help="owner/repo#12, its address, or a text file")
    issue.add_argument("--repo", help="folder or address of the project, if it is not the one of the issue")
    issue.add_argument("--python", default="3.13", help="version of Python for the image (3.13)")
    issue.add_argument("--image", help="start from this image, which already has pytest and the libraries")
    issue.add_argument("--steps", type=int, default=24)
    issue.add_argument("--tokens", type=int, default=120_000)
    issue.add_argument("--minutes", type=float, default=40)
    issue.add_argument("--useless", type=int, default=10, help="stop after this many useless answers in a row (10)")
    issue.add_argument("--dollars", type=float, default=0, help="the most to spend. It needs --price")
    issue.add_argument(
        "--price", type=float, nargs=2, default=(0, 0), metavar=("IN", "OUT"), help="dollars per million tokens"
    )
    issue.add_argument("--timeout", type=float, default=120, help="seconds for the new test (120)")
    issue.add_argument("--suite-timeout", type=float, default=900, help="seconds for the whole suite (900)")
    issue.add_argument("--related", action="store_true", help="only run the test files close to the change")
    issue.add_argument("--out", type=Path, help="folder for this run")
    for name, text in (("log", "every decision of a run"), ("pr", "review a pull request and open it")):
        commands.add_parser(name, help=text).add_argument("run", type=Path)
    ns = parser.parse_args(argv)
    if ns.command == "issue" and ns.dollars and not any(ns.price):
        parser.error("--dollars needs --price, with what your provider charges")
    try:
        if ns.command == "issue":
            return solve_issue(ns)
        print(render(ns.run) if ns.command == "log" else send(ns.run))
        return 0
    except (IssueError, SandboxError, LLMError, PullRequestError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("stopped, nothing was sent", file=sys.stderr)
        return 130
