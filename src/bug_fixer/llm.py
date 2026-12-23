"""Minimal client for any server that speaks the OpenAI chat format: Ollama, llama.cpp, Groq and others."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, model: str | None = None, base_url: str | None = None, timeout: float = 300):
        self.model = model or os.environ.get("BUG_FIXER_LLM", "qwen2.5-coder:7b")
        self.base_url = (base_url or os.environ.get("BUG_FIXER_LLM_URL", "http://localhost:11434/v1")).rstrip("/")
        self.timeout = timeout

    def __call__(self, messages: list[dict]) -> str:
        body = {"model": self.model, "messages": messages, "max_tokens": 1200, "seed": len(messages)}
        body["temperature"] = 0 if len(messages) < 3 else 0.5
        headers = {"Content-Type": "application/json"}
        if key := os.environ.get("BUG_FIXER_LLM_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(f"{self.base_url}/chat/completions", json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.load(response)["choices"][0]["message"]["content"] or ""
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as e:
            raise LLMError(
                f"{self.model} did not answer at {self.base_url}. Is Ollama open, and is the model downloaded? ({e})"
            ) from e
