"""LLM abstraction with two implementations:

- MockLLM   — deterministic, scripted. No network, no key. Powers the tests and a
              keyless demo, and makes the agent loop reproducible.
- GroqLLM   — real tool-calling via Groq's OpenAI-compatible API (set GROQ_API_KEY).

Both return the same `Assistant` shape, so the agent loop is identical either way.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

import httpx

from .config import cfg
from .usage import Usage, estimate_tokens


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Assistant:
    content: Optional[str] = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    # Tokens this reply cost. Real for Groq; an estimate for the mock; None if
    # the provider did not say.
    usage: Optional[Usage] = None


class LLM:
    def chat(self, messages: list[dict], tools: list[dict]) -> Assistant:  # pragma: no cover
        raise NotImplementedError


# ── Mock ────────────────────────────────────────────────────────────────────
class MockLLM(LLM):
    """`plan` is either a list of step dicts returned in order, or a callable
    (messages) -> step dict for reactive behavior. A step is one of:
        {"tool": "name", "args": {...}}   → propose a tool call
        {"content": "final answer"}        → finish
    """

    def __init__(self, plan):
        self.plan = plan
        self.i = 0

    def chat(self, messages: list[dict], tools: list[dict]) -> Assistant:
        step = self.plan(messages) if callable(self.plan) else (
            self.plan[self.i] if self.i < len(self.plan) else {"content": "Done."})
        self.i += 1
        if "tool" in step:
            out = Assistant(tool_calls=[ToolCall(
                id=f"call_{uuid.uuid4().hex[:8]}", name=step["tool"], arguments=step.get("args", {}))])
        else:
            out = Assistant(content=step.get("content", "Done."))
        # No tokenizer offline: estimate (~4 chars/token) and say it is an estimate.
        # A plan step may pin exact numbers with "usage": {"input": n, "output": m}.
        if "usage" in step:
            out.usage = Usage(int(step["usage"].get("input", 0)),
                              int(step["usage"].get("output", 0)), estimated=True)
        else:
            sent = estimate_tokens(messages) + estimate_tokens(tools)
            got = estimate_tokens(out.content or [
                {"name": c.name, "arguments": c.arguments} for c in out.tool_calls])
            out.usage = Usage(sent, got, estimated=True)
        return out


# ── Groq (real) ─────────────────────────────────────────────────────────────
class GroqLLM(LLM):
    def __init__(self):
        self.client = httpx.Client(
            base_url=cfg.groq_base_url,
            headers={"Authorization": f"Bearer {cfg.groq_api_key}"},
            timeout=60,
        )

    def chat(self, messages: list[dict], tools: list[dict]) -> Assistant:
        resp = self.client.post("/chat/completions", json={
            "model": cfg.groq_model, "messages": messages,
            "tools": tools, "tool_choice": "auto", "temperature": 0.2,
        })
        resp.raise_for_status()
        data = resp.json()
        msg = data["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=tc["id"], name=tc["function"]["name"], arguments=args))
        return Assistant(content=msg.get("content"), tool_calls=calls,
                         usage=parse_usage(data.get("usage")))


def parse_usage(u: Optional[dict]) -> Optional[Usage]:
    """Read an OpenAI-compatible `usage` block (Groq uses this format)."""
    if not isinstance(u, dict):
        return None
    try:
        return Usage(int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0))
    except (TypeError, ValueError):
        return None


def default_llm() -> LLM:
    """Real Groq if a key is set, otherwise a mock that does a small canned task —
    so `python -m app run "..."` works with zero configuration."""
    if cfg.groq_api_key:
        return GroqLLM()
    from .mock_plans import default_demo_plan
    return MockLLM(default_demo_plan)
