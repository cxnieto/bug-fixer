"""What the agent may spend, and a line for each thing that it decides."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Budget:
    steps: int = 24
    tokens: int = 120_000
    seconds: float = 2400
    useless: int = 10  # answers in a row that can not be used
    dollars: float = 0  # 0 is no limit
    price_in: float = 0  # dollars for each million tokens
    price_out: float = 0
    used_steps: int = 0
    used_tokens: int = 0
    used_dollars: float = 0
    useless_now: int = 0
    started: float = field(default_factory=time.perf_counter)

    @property
    def used_seconds(self) -> float:
        return time.perf_counter() - self.started

    def over(self, next_call: int = 0) -> str:
        """Which limit does not allow another step. next_call: the most tokens that the next one could use."""
        if self.used_steps >= self.steps:
            return "steps"
        if self.used_tokens + next_call > self.tokens:
            return "tokens"
        if self.dollars and self.used_dollars + next_call * max(self.price_in, self.price_out) / 1e6 > self.dollars:
            return "money"
        if self.useless_now >= self.useless:
            return "useful answers"
        return "seconds" if self.used_seconds >= self.seconds else ""

    def pay(self, tokens_in: int, tokens_out: int) -> None:
        self.used_tokens += tokens_in + tokens_out
        self.used_dollars += (tokens_in * self.price_in + tokens_out * self.price_out) / 1e6

    def spent(self) -> dict:
        money = {"dollars": round(self.used_dollars, 4)} if self.used_dollars else {}
        return {"steps": self.used_steps, "tokens": self.used_tokens, "seconds": round(self.used_seconds, 1)} | money


class Journal:
    """journal.jsonl has every decision, of the model or of the program. transcript.jsonl, the exact texts."""

    def __init__(self, folder: Path, budget: Budget):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.budget, self.entries = folder, budget, []
        for name in ("journal.jsonl", "transcript.jsonl"):
            (folder / name).write_bytes(b"")

    def write(self, who: str, phase: str, action: str, why: str = "", result: str = "", **more) -> None:
        entry = {"n": len(self.entries) + 1, "who": who, "phase": phase, "action": action, "why": why}
        entry |= {"result": result, **more, "spent": self.budget.spent()}
        self.entries.append(entry)
        self._append("journal.jsonl", entry)

    def transcript(self, messages: list[dict], reply: str) -> None:
        self._append("transcript.jsonl", {"step": self.budget.used_steps, "messages": messages, "reply": reply})

    def _append(self, name: str, data: dict) -> None:
        with (self.folder / name).open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")


def render(folder: Path) -> str:
    out = []
    for line in (folder / "journal.jsonl").read_text("utf-8").splitlines():
        e = json.loads(line)
        spent = e["spent"]
        out.append(f"{e['n']:3} {e['phase']:9} {e['who']:7} {e['action']}")
        out += [f"    why: {e['why']}"] if e["why"] else []
        out += [f"    → {e['result']}"] if e["result"] else []
        out.append(f"    spent: {spent['steps']} steps, {spent['tokens']} tokens, {spent['seconds']:.0f} s")
    return "\n".join(out)
