"""Minimal client for any server that speaks the OpenAI chat format: Ollama, llama.cpp, Groq and others."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class Reply:
    text: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float


class LLM:
    def __init__(self, model: str | None = None, base_url: str | None = None, timeout: float = 300):
        self.model = model or os.environ.get("BUG_FIXER_LLM", "qwen2.5-coder:7b")
        self.base_url = (base_url or os.environ.get("BUG_FIXER_LLM_URL", "http://localhost:11434/v1")).rstrip("/")
        self.timeout = timeout

    def __call__(self, messages: list[dict]) -> str:
        return self.chat(messages, 1200, 0 if len(messages) < 3 else 0.5, len(messages)).text

    def chat(self, messages: list[dict], max_tokens: int, temperature: float = 0, seed: int = 0) -> Reply:
        """The answer with the tokens that the server counted, which are the ones that the budget of the agent uses."""
        body = {"model": self.model, "messages": messages, "max_tokens": max_tokens, "seed": seed}
        body["temperature"] = temperature
        headers = {"Content-Type": "application/json"}
        if key := os.environ.get("BUG_FIXER_LLM_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(f"{self.base_url}/chat/completions", json.dumps(body).encode(), headers)
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.load(response)
            text, usage = data["choices"][0]["message"]["content"] or "", data.get("usage") or {}
            text = re.sub(r"^.*</think>\s*", "", text, flags=re.DOTALL)  # code it only considered is not the answer
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as e:
            raise LLMError(
                f"{self.model} did not answer at {self.base_url}. Is Ollama open, and is the model downloaded? ({e})"
            ) from e
        spent = time.perf_counter() - start
        return Reply(text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), spent)
