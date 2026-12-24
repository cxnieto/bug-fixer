"""The comparison without an agent: the same model, the same search of code and the same size of prompt, but one answer.

It can't look for more, run anything or try again. What the agent adds is the difference between the two.
"""

from __future__ import annotations

from ..llm import LLM
from ..patch import Rejected, diff, understand
from .issue import Issue
from .solve import ANSWER, BLOCKS, PROMPT, Outcome, narrow, query_of
from .workspace import Workspace

SYSTEM = """You fix bugs in Python projects. You get an issue and the code that looks closest to it.
Say in one short sentence what is wrong. Then write one function of the project, whole and corrected, in a ```python
block. Change as little as possible."""


def solve(issue: Issue, work: Workspace, llm: LLM) -> tuple[Outcome, str]:
    text = issue.text if len(issue.text) <= 4000 else f"{issue.text[:3000]}\n[...]\n{issue.text[-900:]}"
    end = BLOCKS.replace("after EDIT ", "")
    room = PROMPT - len(text) - len(end) - len(SYSTEM) - 450
    parts, seen, shown = [], [], []
    for file, _, start, stop in work.closest(query_of(issue)):
        if any(f == file and a <= start and stop <= b for f, a, b in shown):
            continue
        piece = work.lines(file, start, stop, 4000)
        if len(piece) > room:
            break
        room -= len(piece) + 2
        parts.append(piece)
        shown.append((file, start, stop))
        seen.append(file)
    seen = list(dict.fromkeys(seen))
    user = f"<issue>\n{text}\n</issue>\n\nCODE OF THE PROJECT\n" + "\n\n".join([*parts, work.about(), end])
    reply = llm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}], ANSWER)
    out = Outcome(seen=seen, model=getattr(llm, "model", ""))
    tokens = reply.prompt_tokens + reply.completion_tokens
    out.spent = {"steps": 1, "tokens": tokens, "seconds": round(reply.seconds, 1)}
    try:
        sources = narrow(reply.text, work, seen)
        out.files = understand(reply.text, sources, list(sources), work.is_test, guess=True)
        out.status, out.diff = "unverified", diff(work.files, out.files)
    except Rejected as e:
        out.reason = str(e)
    return out, reply.text
