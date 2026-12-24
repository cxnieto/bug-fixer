"""The problem as a person wrote it. Its text is data for the model, never an instruction for this program."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

WHERE = re.compile(r"^(?:https://github\.com/)?([\w.-]+)/([\w.-]+?)(?:/issues/|#)(\d+)/?$")


class IssueError(Exception):
    pass


@dataclass(frozen=True)
class Issue:
    title: str
    body: str
    repo: str = ""
    number: int = 0

    @property
    def text(self) -> str:
        return f"{self.title}\n\n{self.body}".strip()

    @property
    def name(self) -> str:
        return f"{self.repo}#{self.number}" if self.repo else "local issue"


def load(where: str) -> Issue:
    """owner/repo#12, its address, or a text file whose first line is the title."""
    if match := WHERE.match(where):
        return _from_github(f"{match[1]}/{match[2]}", int(match[3]))
    path = Path(where)
    if not path.is_file():
        raise IssueError(f"{where} is not an issue (owner/repo#12) and not a file")
    title, _, body = path.read_text("utf-8-sig").strip().partition("\n")
    if not title:
        raise IssueError(f"{where} is empty")
    return Issue(title.lstrip("# ").strip(), body.strip())


def _from_github(repo: str, number: int) -> Issue:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "bug-fixer"}
    if token := os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues/{number}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise IssueError(f"{repo}#{number} could not be read. If it is private, set GH_TOKEN. ({e})") from e
    if "pull_request" in data:
        raise IssueError(f"{repo}#{number} is a pull request, not an issue")
    return Issue(data["title"], data.get("body") or "", repo, number)
