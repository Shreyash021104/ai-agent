"""The agent's tools. Each tool has a name, a description, and a JSON-schema for
its arguments (this is exactly what a tool-calling LLM needs), plus an `execute`
that returns a string result. Tools fail by raising ToolError; the agent decides
whether to retry, recover, or trip the circuit breaker."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable

import httpx

from .config import cfg
from .sandbox import SandboxError, get_sandbox


class ToolError(Exception):
    """A tool failed. The message is fed back to the model as the tool result."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict            # JSON schema
    fn: Callable[[dict], str]
    # True for tools that change something outside the conversation (run code,
    # write files). These are the ones a human is asked to approve in approval mode.
    side_effects: bool = False
    # Where the tool comes from: "builtin", or "mcp:<server>" for MCP tools.
    source: str = "builtin"

    def spec(self) -> dict:
        # OpenAI/Groq tool-calling format.
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


TOOLS: dict[str, Tool] = {}


def tool(name: str, description: str, parameters: dict, *, side_effects: bool = False):
    def deco(fn: Callable[[dict], str]) -> Callable[[dict], str]:
        TOOLS[name] = Tool(name, description, parameters, fn, side_effects)
        return fn
    return deco


def tool_specs() -> list[dict]:
    return [t.spec() for t in list(TOOLS.values())]


_JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
               "object": dict, "array": list}


def validate_args(name: str, args) -> dict:
    """Check arguments against a tool's JSON schema (top level only): it must be an
    object, use only declared keys, include the required ones, and match each
    declared type. Used when a human edits a call's arguments before approving it,
    so an edit can never smuggle in a different tool or a malformed call."""
    t = TOOLS.get(name)
    if t is None:
        raise ToolError(f"unknown tool {name!r}")
    if not isinstance(args, dict):
        raise ToolError("arguments must be a JSON object")
    props = t.parameters.get("properties", {})
    extra = sorted(set(args) - set(props))
    if extra:
        raise ToolError(f"unknown argument(s) for {name}: {', '.join(extra)}")
    missing = [k for k in t.parameters.get("required", []) if k not in args]
    if missing:
        raise ToolError(f"missing required argument(s) for {name}: {', '.join(missing)}")
    for k, v in args.items():
        typ = props[k].get("type")
        py = _JSON_TYPES.get(typ)
        if py is None:
            continue
        if not isinstance(v, py) or (typ in ("integer", "number") and isinstance(v, bool)):
            raise ToolError(f"argument {k!r} of {name} must be a {typ}")
    return dict(args)


def tool_catalog() -> list[dict]:
    """Every tool the model can call right now, for the Tools tab and CLI."""
    return [{"name": t.name, "description": t.description, "source": t.source,
             "side_effects": t.side_effects, "parameters": t.parameters} for t in list(TOOLS.values())]


def side_effect_tools() -> list[str]:
    """Names of tools that act on the outside world (the default approval set)."""
    return [t.name for t in list(TOOLS.values()) if t.side_effects]


# ── Workspace helpers (path-traversal safe) ────────────────────────────────
def _safe_path(rel: str) -> str:
    root = os.path.realpath(cfg.workspace_dir)
    os.makedirs(root, exist_ok=True)
    full = os.path.realpath(os.path.join(root, rel))
    if full != root and not full.startswith(root + os.sep):
        raise ToolError(f"path {rel!r} escapes the workspace")
    return full


# ── Tools ──────────────────────────────────────────────────────────────────
@tool("web_search", "Search the web for up-to-date information.",
      {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})
def web_search(args: dict) -> str:
    query = args.get("query", "").strip()
    if not query:
        raise ToolError("query is required")
    try:
        r = httpx.get("https://api.duckduckgo.com/",
                      params={"q": query, "format": "json", "no_html": 1},
                      timeout=cfg.tool_timeout_seconds)
        data = r.json()
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"search failed: {e}")
    if data.get("AbstractText"):
        return f"{data['AbstractText']} (source: {data.get('AbstractSource','')})"
    topics = [t.get("Text", "") for t in data.get("RelatedTopics", []) if t.get("Text")]
    if topics:
        return " | ".join(topics[:3])
    return "No instant answer found."


@tool("run_code", "Execute a short Python snippet and return its stdout/stderr. Runs in the "
      "configured sandbox (see SANDBOX) with a timeout; the working directory is the agent's workspace.",
      {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
      side_effects=True)
def run_code(args: dict) -> str:
    code = args.get("code", "")
    if not code.strip():
        raise ToolError("code is required")
    _safe_path(".")  # make sure the workspace exists
    try:
        res = get_sandbox().run(code, cfg.tool_timeout_seconds)
    except SandboxError as e:
        raise ToolError(f"sandbox: {e}")
    if res.timed_out:
        raise ToolError(f"code timed out after {cfg.tool_timeout_seconds}s")
    out = (res.stdout or "") + (("\n[stderr] " + res.stderr) if res.stderr else "")
    out = out.strip()
    if res.returncode != 0 and not out:
        raise ToolError(f"code exited with status {res.returncode}")
    return out[:4000] or "(no output)"


@tool("write_file", "Write text to a file in the agent's workspace.",
      {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
       "required": ["path", "content"]},
      side_effects=True)
def write_file(args: dict) -> str:
    path = _safe_path(args["path"])
    with open(path, "w") as f:
        f.write(args.get("content", ""))
    return f"wrote {len(args.get('content',''))} bytes to {args['path']}"


@tool("read_file", "Read a file from the agent's workspace.",
      {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})
def read_file(args: dict) -> str:
    path = _safe_path(args["path"])
    if not os.path.exists(path):
        raise ToolError(f"file {args['path']!r} not found")
    with open(path) as f:
        return f.read()[:4000]
