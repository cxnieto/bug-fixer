"""The pull request: ready on the disk, and only a person can send it.

There is no option to skip the question. The agent and the model have no way to call this, and what is sent is exactly
the text that was shown.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from ..patch import diff
from ..sandbox import read_code, write_code
from .issue import Issue
from .solve import Outcome


class PullRequestError(Exception):
    pass


def git(folder: Path, *args: str) -> str:
    command = ["git", "-c", f"core.hooksPath={os.devnull}", *args]
    done = subprocess.run(command, cwd=folder, capture_output=True)
    if done.returncode:
        raise PullRequestError(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()[-600:]}")
    return done.stdout.decode("utf-8", "replace").strip()


def describe(issue: Issue, out: Outcome) -> tuple[str, str]:
    """Title and body. The facts come from the runs; only the explanation is of the model, and it says so."""
    title = f"Fix: {' '.join(issue.title.split())}"[:100]
    ran = "the whole suite" if out.checked == ["all"] else ", ".join(f"`{c}`" for c in out.checked)
    body = [f"Fixes #{issue.number}" if issue.number else f"Issue: {_quiet(issue.title)}"]
    body += ["## What changes", _quiet(out.explanation) or "The model gave no explanation."]
    body += ["_Written by the model. Check it against the diff._", "## How it was checked"]
    facts = [f"New test `{out.test_file}`: it failed before the change and it passes after it."]
    facts += [f"Tests that already existed ({ran}): {out.kept} passed before and still pass."]
    if out.already_failing:
        facts += [f"{out.already_failing} tests failed already without this change, and were left out."]
    facts += ["Everything ran in Docker without network."]
    body += ["\n".join(f"- {f}" for f in facts), "## Read this before merging"]
    body += [
        "Passing the tests is not being right. The new test was also written by the model, from its reading of the "
    ]
    body[-1] += "issue, so check that it asserts what the issue asks for."
    s = out.spent
    body += [f"_Made by bug-fixer with {out.model}: {s['steps']} steps, {s['tokens']} tokens, {s['seconds']:.0f} s._"]
    return title, "\n\n".join(body) + "\n"


def _quiet(text: str) -> str:
    """Without mentions or links to other issues, which would send notifications to people."""
    return re.sub(r"([@#])(?=\w)", "\\1\u200b", text)


def prepare(folder: Path, issue: Issue, out: Outcome, base: str) -> Path:
    if out.status != "verified":
        raise PullRequestError(f"only a verified change can be a pull request, and this one is {out.status}")
    title, body = describe(issue, out)
    data = {"repo": issue.repo, "number": issue.number, "base": base, "title": title}
    data["branch"] = f"bug-fixer/issue-{issue.number}"
    (folder / "pr.json").write_text(json.dumps(data, indent=1) + "\n", "utf-8")
    (folder / "PR.md").write_text(body, "utf-8")
    return folder / "PR.md"


def send(
    folder: Path,
    ask: Callable[[str], str] = input,
    person: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty(),
) -> str:
    """Shows everything, waits for a person to write the name of the issue, and only then pushes and opens."""
    try:
        data = json.loads((folder / "pr.json").read_text("utf-8"))
    except FileNotFoundError as e:
        raise PullRequestError(f"{folder} has no pull request ready") from e
    if not data["repo"]:
        raise PullRequestError("this issue is not of GitHub. Use change.patch and the new test by hand")
    if not person():
        raise PullRequestError("a pull request needs a person at a terminal to approve it")
    if not shutil.which("gh"):
        raise PullRequestError("GitHub CLI (gh) is needed to open the pull request")
    outcome = json.loads((folder / "outcome.json").read_text("utf-8"))
    body, patch = (folder / "PR.md").read_text("utf-8"), outcome["diff"]
    name = f"{data['repo']}#{data['number']}"
    print(f"{data['title']}\n{data['repo']}, branch {data['branch']}, into {data['base']}\n\n{body}\n{patch}")
    print(f"New file {outcome['test_file']}:\n\n{outcome['test']}\n")
    if ask(f"To push this and open the pull request, write {name}: ").strip() != name:
        return "Nothing was sent."
    clone = folder / "repo"
    git(clone, "checkout", "-q", "-B", data["branch"], "HEAD")
    # Whole files and not the patch, which does not know if the lines of each file end as in Windows.
    if diff({n: read_code(clone / n) for n in outcome["files"]}, outcome["files"]) != patch:
        raise PullRequestError("the clone is not as the agent left it, so nothing was sent")
    for name, text in outcome["files"].items():
        write_code(clone / name, text)
        git(clone, "add", "--", name)
    test = clone / outcome["test_file"]
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_bytes(outcome["test"].encode("utf-8"))
    git(clone, "add", "--", outcome["test_file"])
    git(clone, "commit", "-q", "-m", data["title"], "-m", f"Fixes #{data['number']}")
    git(clone, "push", "-q", "origin", f"{data['branch']}:{data['branch']}")
    command = ["gh", "pr", "create", "--repo", data["repo"], "--head", data["branch"], "--base", data["base"]]
    command += ["--title", data["title"], "--body-file", "-"]
    done = subprocess.run(command, input=body.encode("utf-8"), capture_output=True)
    if done.returncode:
        raise PullRequestError(f"the branch is pushed, but gh failed: {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout.decode("utf-8", "replace").strip()
