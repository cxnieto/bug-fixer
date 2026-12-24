"""bug-fixer path/to/project"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .fixer import Fixer, Result, write
from .llm import LLM, LLMError
from .sandbox import SandboxError


def show(result: Result) -> None:
    if result.places:
        print("\nMost suspicious places:")
        for p in result.places[:5]:
            print(f"  {p.score:.2f}  {p.file}:{p.lines[0][0]}  {p.name or 'constants'}")
    print(f"\n{result.message}")
    if result.diff:
        print(f"\nFound by the {result.how} in {result.seconds:.0f} s, after {result.tried} tries:\n\n{result.diff}")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("issue", "log", "pr"):
        from .agent.cli import main as agent

        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8", errors="replace")
        return agent(argv)
    parser = argparse.ArgumentParser(
        prog="bug-fixer",
        description="Fixes a failing test on a copy of the project and proves it with the whole suite.",
        epilog="To start from an issue and not from a test: bug-fixer issue --help",
    )
    parser.add_argument("project", type=Path)
    parser.add_argument("--test", action="append", metavar="ID", help="fix only this test, as pytest writes it")
    parser.add_argument("--how", choices=["search", "model", "both"], default="both")
    parser.add_argument("--changes", type=int, default=300, help="how many small changes to try (300)")
    parser.add_argument("--answers", type=int, default=5, help="how many answers to ask the model for (5)")
    parser.add_argument("--timeout", type=float, default=60, help="seconds for the whole suite (60)")
    parser.add_argument("--python", help="the Python that has the libraries of the project (its .venv, if it has one)")
    parser.add_argument("--docker", metavar="IMAGE", help="run the tests in this image, which needs pytest")
    parser.add_argument("--apply", action="store_true", help="write the fix in the project")
    ns = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    fixer = Fixer(
        ns.project,
        ask=None if ns.how == "search" else LLM(),
        search=ns.how != "model",
        tests=ns.test,
        changes=ns.changes,
        answers=ns.answers,
        timeout=ns.timeout,
        docker=ns.docker,
        python=ns.python,
        log=lambda text: print(text, file=sys.stderr, flush=True),
    )
    try:
        result = fixer.fix()
        show(result)
        if result.status == "fixed":
            if ns.apply:
                write(ns.project, result)
                print("The fix is written. Read it before you commit it.")
            else:
                print("Nothing was changed in your project. Add --apply to write it.")
    except (SandboxError, LLMError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("stopped, nothing was changed", file=sys.stderr)
        return 130
    return {"fixed": 0, "not_fixed": 1, "not_reproduced": 2}[result.status]
