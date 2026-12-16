"""Plug in tools from MCP servers, with a hand-written client (no SDK).

MCP (Model Context Protocol) is the common way tools are shared between agents.
A server is a program we start ourselves; we talk to it with JSON-RPC 2.0, one
JSON message per line on its stdin/stdout (the "stdio" transport):

    1. initialize           -> the server says who it is and what it supports
    2. notifications/initialized
    3. tools/list           -> name, description, inputSchema, annotations
    4. tools/call           -> content items (text, images, ...) and isError

Each remote tool becomes an ordinary Loop tool named "<server>__<tool>", so the
agent loop, approvals, budgets, the circuit breaker and the trace treat it
exactly like a built-in tool.

Safety (the MCP spec says clients MUST treat tool annotations as untrusted
unless the server is trusted, and SHOULD keep a human able to deny calls):
  * every MCP tool is "side-effecting" (asks first in approval mode) unless its
    server is marked "trusted": true AND the tool says readOnlyHint: true;
  * a server does not inherit the app's environment (no GROQ_API_KEY,
    DATABASE_URL, SANDBOX_TOKEN): it gets PATH/HOME/locale plus only the
    variables you list for it in the config;
  * every call has a timeout, and output is capped before it reaches the model.

Config file (same shape as Claude Desktop / Cursor), path from MCP_CONFIG,
default ./mcp.json:

    {"mcpServers": {
        "notes": {"command": "python", "args": ["examples/mcp_notes_server.py"],
                  "env": {"NOTES_DIR": "workspace"}, "trusted": true, "timeout": 20}}}

"env" values may reference the app's environment as "${NAME}" (only the names
you write are passed through)."""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from .config import cfg
from .tools import TOOLS, Tool, ToolError

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "loop-agent", "version": "1.4.0"}
MAX_RESULT_CHARS = 4000
_SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SAFE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "SYSTEMROOT")


class MCPError(Exception):
    """The server could not be started, spoke the protocol wrong, or timed out."""


def tool_name(server: str, tool: str) -> str:
    """Loop name for a server's tool. Model APIs accept [A-Za-z0-9_-]{1,64}."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")[:64]


def _expand(value: str) -> str:
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), value)


@dataclass
class ServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    trusted: bool = False
    timeout: float = 0.0          # 0 = TOOL_TIMEOUT_SECONDS

    @classmethod
    def parse(cls, name: str, raw) -> "ServerConfig":
        if not _SERVER_NAME.match(name):
            raise MCPError(f"server name {name!r} must be 1-32 letters, digits, '_' or '-'")
        if not isinstance(raw, dict) or not isinstance(raw.get("command"), str) or not raw["command"]:
            raise MCPError(f"server {name!r} needs a \"command\" string")
        args = raw.get("args", [])
        env = raw.get("env", {})
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise MCPError(f"server {name!r}: \"args\" must be a list of strings")
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise MCPError(f"server {name!r}: \"env\" must map names to strings")
        if "url" in raw:
            raise MCPError(f"server {name!r}: only stdio servers (\"command\") are supported for now")
        try:
            timeout = float(raw.get("timeout", 0) or 0)
        except (TypeError, ValueError):
            raise MCPError(f"server {name!r}: \"timeout\" must be a number of seconds")
        return cls(name, raw["command"], args, env, bool(raw.get("trusted", False)), max(0.0, timeout))


class MCPServer:
    """One running MCP server process and the JSON-RPC conversation with it.

    Thread safe: several agent runs (API worker threads) may call tools at once;
    replies are matched to requests by id."""

    def __init__(self, conf: ServerConfig):
        self.conf = conf
        self.proc: Optional[subprocess.Popen] = None
        self.info: dict = {}
        self.tools: list[dict] = []
        self.stderr_tail: deque[str] = deque(maxlen=20)
        self._next_id = 0
        self._waiting: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()        # guards ids, _waiting, writes
        self._start_lock = threading.Lock()  # one (re)start at a time

    # ── process ────────────────────────────────────────────────────────────
    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def timeout(self) -> float:
        return self.conf.timeout or cfg.tool_timeout_seconds

    def _env(self) -> dict:
        env = {k: os.environ[k] for k in _SAFE_ENV if k in os.environ}
        env.update({k: _expand(v) for k, v in self.conf.env.items()})
        return env

    def start(self) -> None:
        with self._start_lock:
            if self.alive:
                return
            try:
                self.proc = subprocess.Popen(
                    [self.conf.command, *self.conf.args], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self._env(),
                    text=True, encoding="utf-8", errors="replace", bufsize=1)
            except OSError as e:
                raise MCPError(f"could not start {self.conf.command!r}: {e}")
            proc = self.proc
            threading.Thread(target=self._read_stdout, args=(proc,), daemon=True).start()
            threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
            try:
                self.info = self._request("initialize", {
                    "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                    "clientInfo": CLIENT_INFO}, timeout=max(self.timeout, 10))
                self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                self.tools = self._list_tools()
            except Exception:
                self.stop()
                raise

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        self._fail_waiting("server stopped")

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.stderr_tail.append(f"[non-JSON on stdout] {line[:200]}")
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg:
                # A request or notification from the server. We offer no client
                # features (sampling, roots...), so requests get "method not found".
                if "id" in msg:
                    self._send({"jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32601, "message": "not supported by this client"}})
                continue
            with self._lock:
                q = self._waiting.pop(msg.get("id"), None)
            if q is not None:
                q.put(msg)
        self._fail_waiting(f"server exited (code {proc.poll()})")

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        for line in proc.stderr:
            self.stderr_tail.append(line.rstrip()[:300])

    def _fail_waiting(self, why: str) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, {}
        for q in waiting.values():
            q.put({"error": {"code": -1, "message": why}})

    # ── JSON-RPC ───────────────────────────────────────────────────────────
    def _send(self, msg: dict) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            raise MCPError("server is not running")
        try:
            with self._lock:
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise MCPError(f"server closed its input: {e}")

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        q: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            self._waiting[rid] = q
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            try:
                msg = q.get(timeout=timeout)
            except queue.Empty:
                # Tell the server we gave up (spec: notifications/cancelled).
                try:
                    self._send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                "params": {"requestId": rid, "reason": "timeout"}})
                except MCPError:
                    pass
                raise MCPError(f"{method} timed out after {timeout:g}s")
        finally:
            with self._lock:
                self._waiting.pop(rid, None)
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            raise MCPError(f"{method} failed: {err.get('message', 'unknown error')}")
        result = msg.get("result")
        return result if isinstance(result, dict) else {}

    def _list_tools(self) -> list[dict]:
        tools, cursor = [], None
        for _ in range(50):  # pagination, with a hard stop
            res = self._request("tools/list", {"cursor": cursor} if cursor else {}, self.timeout)
            tools += [t for t in res.get("tools", []) if isinstance(t, dict) and isinstance(t.get("name"), str)]
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    def call(self, name: str, arguments: dict) -> str:
        if not self.alive:
            self.start()  # restart a server that died since the last call
        try:
            res = self._request("tools/call", {"name": name, "arguments": arguments}, self.timeout)
        except MCPError as e:
            if "timed out" in str(e):
                # Most servers handle one request at a time, so a stuck call would
                # block every later one. Stop it; the next call starts it fresh.
                self.stop()
                raise MCPError(f"{e}; the server was stopped and restarts on the next call")
            raise
        text = content_to_text(res)
        if res.get("isError"):
            raise ToolError(text or "the MCP tool reported an error")
        return text or "(no output)"


def content_to_text(result: dict) -> str:
    """Flatten an MCP tool result into the plain text the model sees."""
    parts = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind in ("image", "audio"):
            size = len(item.get("data") or "") * 3 // 4
            parts.append(f"[{kind}: {item.get('mimeType', '?')}, about {size:,} bytes, not shown to the model]")
        elif kind == "resource_link":
            parts.append(f"[resource: {item.get('name') or ''} {item.get('uri', '')}]".replace("  ", " "))
        elif kind == "resource":
            res = item.get("resource") or {}
            parts.append(str(res["text"]) if "text" in res else f"[resource: {res.get('uri', '')}]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts).strip()
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + f"\n[truncated: {len(text):,} characters in total]"
    return text


# ── Registry: config file → running servers → entries in TOOLS ─────────────
class MCPRegistry:
    def __init__(self):
        self.servers: dict[str, MCPServer] = {}
        self.errors: dict[str, str] = {}     # server name (or "config") -> problem
        self.skipped: dict[str, str] = {}    # tool name -> why it was not added
        self.registered: list[str] = []      # Loop tool names we added to TOOLS
        self.path: Optional[str] = None
        self._lock = threading.Lock()

    @staticmethod
    def config_path() -> Optional[str]:
        p = os.getenv("MCP_CONFIG", "").strip()
        if p:
            return p
        return "mcp.json" if os.path.exists("mcp.json") else None

    def load(self, path: Optional[str] = None) -> "MCPRegistry":
        """(Re)start every configured server and register its tools. A broken
        server is reported in `errors` and never stops the others or the app."""
        with self._lock:
            self._shutdown()
            self.path = path if path is not None else self.config_path()
            if not self.path:
                return self
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
                servers = raw.get("mcpServers") if isinstance(raw, dict) else None
                if not isinstance(servers, dict):
                    raise MCPError("expected an object with an \"mcpServers\" object inside")
            except (OSError, ValueError, MCPError) as e:
                self.errors["config"] = f"{self.path}: {e}"
                return self
            for name, conf_raw in servers.items():
                try:
                    conf = ServerConfig.parse(name, conf_raw)
                    server = MCPServer(conf)
                    server.start()
                except (MCPError, ToolError) as e:
                    self.errors[name] = str(e)
                    continue
                self.servers[name] = server
                self._register(server)
            return self

    def _register(self, server: MCPServer) -> None:
        for t in server.tools:
            loop_name = tool_name(server.conf.name, t["name"])
            if loop_name in TOOLS:
                self.skipped[loop_name] = "a tool with this name already exists"
                continue
            schema = t.get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type", "object") != "object":
                schema = {"type": "object", "properties": {}}
            ann = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
            read_only = server.conf.trusted and ann.get("readOnlyHint") is True
            remote = t["name"]

            def fn(args: dict, _s=server, _n=remote) -> str:
                try:
                    return _s.call(_n, args)
                except MCPError as e:
                    raise ToolError(f"MCP server {_s.conf.name!r}: {e}")

            desc = (t.get("description") or t.get("title") or remote)[:1000]
            TOOLS[loop_name] = Tool(loop_name, f"[MCP {server.conf.name}] {desc}", schema, fn,
                                    side_effects=not read_only, source=f"mcp:{server.conf.name}")
            self.registered.append(loop_name)

    def _shutdown(self) -> None:
        for n in self.registered:
            TOOLS.pop(n, None)
        for s in self.servers.values():
            s.stop()
        self.servers, self.errors, self.skipped, self.registered = {}, {}, {}, []

    def close(self) -> None:
        with self._lock:
            self._shutdown()

    def status(self) -> dict:
        servers = []
        for name, s in self.servers.items():
            tools = [n for n in self.registered if TOOLS.get(n) and TOOLS[n].source == f"mcp:{name}"]
            servers.append({"name": name, "connected": s.alive, "trusted": s.conf.trusted,
                            "command": " ".join([s.conf.command, *s.conf.args]),
                            "server_info": s.info.get("serverInfo"), "tools": tools,
                            "stderr_tail": list(s.stderr_tail)[-5:], "error": None})
        for name, err in self.errors.items():
            if name != "config":
                servers.append({"name": name, "connected": False, "trusted": False, "command": "",
                                "server_info": None, "tools": [], "stderr_tail": [], "error": err})
        return {"config_path": self.path, "config_error": self.errors.get("config"),
                "servers": servers, "skipped": self.skipped}


registry = MCPRegistry()

