"""MCP tools: the hand-written stdio client, the registry that turns server tools
into Loop tools, approval gating, and the HTTP endpoints. All servers here are
local Python scripts, so no network and no API key are needed."""
import json
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import api
from app.agent import Agent, Decision
from app.llm import MockLLM
from app.mcp import MCPError, MCPRegistry, ServerConfig, content_to_text, registry, tool_name
from app.mock_plans import default_demo_plan
from app.tools import TOOLS, ToolError, side_effect_tools

ROOT = Path(__file__).resolve().parent.parent
NOTES_SERVER = str(ROOT / "examples" / "mcp_notes_server.py")

# A misbehaving-on-purpose server: slow tools, a crash, a server-to-client
# request, paginated tools/list, and a tool that reports the env it was given.
FAKE_SERVER = textwrap.dedent('''
    import json, os, sys, time
    PAGES = [[{"name": "echo", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
              {"name": "env", "inputSchema": {"type": "object"}}],
             [{"name": "sleep", "inputSchema": {"type": "object"}},
              {"name": "die", "inputSchema": {"type": "object"}},
              {"name": "ask_client", "inputSchema": {"type": "object"}},
              {"name": "bad name!", "description": "odd characters", "inputSchema": None}]]
    pending = {}
    def out(m):
        sys.stdout.write(json.dumps(m) + "\\n"); sys.stdout.flush()
    for line in sys.stdin:
        m = json.loads(line)
        if "method" not in m:                      # a reply to our request
            req = pending.pop(m.get("id"))
            out({"jsonrpc": "2.0", "id": req, "result": {"content": [{"type": "text", "text": json.dumps(m.get("error"))}]}})
            continue
        if "id" not in m:
            continue
        meth, p = m["method"], m.get("params", {})
        if meth == "initialize":
            out({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": p["protocolVersion"],
                 "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "0"}}})
        elif meth == "tools/list":
            page = int(p.get("cursor") or 0)
            res = {"tools": PAGES[page]}
            if page + 1 < len(PAGES):
                res["nextCursor"] = str(page + 1)
            out({"jsonrpc": "2.0", "id": m["id"], "result": res})
        elif meth == "tools/call":
            n, a = p["name"], p.get("arguments", {})
            if n == "echo":
                out({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": a.get("text", "")}]}})
            elif n == "env":
                out({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": json.dumps(dict(os.environ))}]}})
            elif n == "sleep":
                time.sleep(30)
            elif n == "die":
                sys.stderr.write("dying on purpose\\n"); sys.stderr.flush(); os._exit(3)
            elif n == "ask_client":
                pending[900] = m["id"]
                out({"jsonrpc": "2.0", "id": 900, "method": "sampling/createMessage", "params": {}})
            else:
                out({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32602, "message": "Unknown tool: " + n}})
''')


@pytest.fixture(autouse=True)
def _close_registry():
    yield
    registry.close()


def _config(tmp_path, servers: dict) -> str:
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps({"mcpServers": servers}))
    return str(p)


@pytest.fixture
def fake_cfg(tmp_path):
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER)
    return _config(tmp_path, {"fake": {"command": sys.executable, "args": [str(script)],
                                       "env": {"FROM_CONFIG": "yes", "PASSED": "${MCP_TEST_PASSTHROUGH}"},
                                       "timeout": 2}})


@pytest.fixture
def notes_cfg(tmp_path):
    return _config(tmp_path, {"notes": {"command": sys.executable, "args": [NOTES_SERVER],
                                        "env": {"NOTES_DIR": str(tmp_path)}, "trusted": True}})


# ── Pure helpers ───────────────────────────────────────────────────────────
def test_tool_names_are_safe_for_model_apis():
    assert tool_name("notes", "add_note") == "notes__add_note"
    assert tool_name("s", "bad name!") == "s__bad_name_"
    assert len(tool_name("s", "x" * 200)) == 64


def test_content_to_text_flattens_every_content_type():
    res = {"content": [{"type": "text", "text": "hello"},
                       {"type": "image", "data": "A" * 400, "mimeType": "image/png"},
                       {"type": "resource_link", "uri": "file:///a.txt", "name": "a.txt"},
                       {"type": "resource", "resource": {"uri": "file:///b", "text": "inline text"}}]}
    out = content_to_text(res)
    assert out.splitlines() == ["hello", "[image: image/png, about 300 bytes, not shown to the model]",
                                "[resource: a.txt file:///a.txt]", "inline text"]
    assert content_to_text({"content": [], "structuredContent": {"n": 1}}) == '{"n": 1}'
    long = content_to_text({"content": [{"type": "text", "text": "x" * 5000}]})
    assert long.startswith("x" * 4000) and "truncated: 5,000 characters" in long


@pytest.mark.parametrize("name, raw, msg", [
    ("bad name", {"command": "x"}, "must be 1-32"),
    ("s", {"args": []}, "needs a \"command\""),
    ("s", {"command": "x", "args": "notalist"}, "\"args\" must be a list"),
    ("s", {"command": "x", "env": {"A": 1}}, "\"env\" must map"),
    ("s", {"command": "x", "url": "http://x"}, "only stdio"),
    ("s", {"command": "x", "timeout": "soon"}, "\"timeout\" must be"),
])
def test_server_config_is_validated(name, raw, msg):
    with pytest.raises(MCPError, match=msg):
        ServerConfig.parse(name, raw)


# ── Client against a real subprocess ───────────────────────────────────────
def test_registry_registers_paginated_tools_and_calls_them(fake_cfg):
    reg = MCPRegistry().load(fake_cfg)
    try:
        names = [n for n in TOOLS if n.startswith("fake__")]
        # Both pages of tools/list were read; odd names are made model-safe.
        assert sorted(names) == ["fake__ask_client", "fake__bad_name_", "fake__die", "fake__echo",
                                 "fake__env", "fake__sleep"]
        assert TOOLS["fake__bad_name_"].parameters == {"type": "object", "properties": {}}
        assert TOOLS["fake__echo"].fn({"text": "hi"}) == "hi"
        assert TOOLS["fake__echo"].source == "mcp:fake"
        st = reg.status()
        assert st["servers"][0]["connected"] and st["servers"][0]["server_info"]["name"] == "fake"
    finally:
        reg.close()
    assert not [n for n in TOOLS if n.startswith("fake__")]   # close() unregisters


def test_server_gets_no_app_secrets_only_listed_env(fake_cfg, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_must_not_leak")
    monkeypatch.setenv("SANDBOX_TOKEN", "also_secret")
    monkeypatch.setenv("MCP_TEST_PASSTHROUGH", "explicitly passed")
    reg = MCPRegistry().load(fake_cfg)
    try:
        env = json.loads(TOOLS["fake__env"].fn({}))
    finally:
        reg.close()
    assert "GROQ_API_KEY" not in env and "SANDBOX_TOKEN" not in env and "DATABASE_URL" not in env
    assert env["FROM_CONFIG"] == "yes" and env["PASSED"] == "explicitly passed"


def test_slow_tool_times_out_and_server_keeps_working(fake_cfg):
    reg = MCPRegistry().load(fake_cfg)
    try:
        with pytest.raises(ToolError, match="timed out after 2s"):
            TOOLS["fake__sleep"].fn({})
        assert TOOLS["fake__echo"].fn({"text": "still here"}) == "still here"
    finally:
        reg.close()


def test_crashed_server_reports_error_then_restarts_on_next_call(fake_cfg):
    reg = MCPRegistry().load(fake_cfg)
    try:
        with pytest.raises(ToolError, match="server exited"):
            TOOLS["fake__die"].fn({})
        assert "dying on purpose" in "\n".join(reg.servers["fake"].stderr_tail)
        assert TOOLS["fake__echo"].fn({"text": "back"}) == "back"   # restarted
    finally:
        reg.close()


def test_server_requests_to_the_client_are_refused_not_hung(fake_cfg):
    reg = MCPRegistry().load(fake_cfg)
    try:
        out = json.loads(TOOLS["fake__ask_client"].fn({}))
    finally:
        reg.close()
    assert out["code"] == -32601


def test_tool_errors_become_tool_errors(notes_cfg):
    registry.load(notes_cfg)
    with pytest.raises(ToolError, match="text must not be empty"):
        TOOLS["notes__add_note"].fn({"text": "  "})


def test_broken_servers_are_reported_and_do_not_block_others(tmp_path):
    path = _config(tmp_path, {
        "missing": {"command": "/definitely/not/a/program"},
        "silent": {"command": sys.executable, "args": ["-c", "import sys; sys.stdin.read()"], "timeout": 1},
        "notes": {"command": sys.executable, "args": [NOTES_SERVER], "env": {"NOTES_DIR": str(tmp_path)}}})
    reg = MCPRegistry().load(path)
    try:
        assert "could not start" in reg.errors["missing"]
        assert "initialize timed out" in reg.errors["silent"]
        assert "notes__add_note" in TOOLS
        by_name = {s["name"]: s for s in reg.status()["servers"]}
        assert by_name["missing"]["error"] and by_name["notes"]["connected"]
    finally:
        reg.close()


def test_bad_config_file_is_reported(tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text("{not json")
    reg = MCPRegistry().load(str(p))
    assert reg.status()["config_error"].startswith(str(p))
    p.write_text('{"servers": {}}')
    assert "mcpServers" in MCPRegistry().load(str(p)).status()["config_error"]


def test_name_clash_with_a_builtin_is_skipped(tmp_path):
    srv = tmp_path / "clash.py"
    srv.write_text(FAKE_SERVER)
    # Pretend a tool named fake__echo already exists before the server loads.
    TOOLS["fake__echo"] = TOOLS["read_file"]
    try:
        reg = MCPRegistry().load(_config(tmp_path, {"fake": {"command": sys.executable, "args": [str(srv)]}}))
        assert reg.skipped == {"fake__echo": "a tool with this name already exists"}
        assert TOOLS["fake__echo"] is TOOLS["read_file"]
        reg.close()
        assert TOOLS["fake__echo"] is TOOLS["read_file"]   # we never remove what we did not add
    finally:
        TOOLS.pop("fake__echo", None)


# ── Safety: which MCP tools ask first ──────────────────────────────────────
def test_trusted_read_only_tools_run_freely_everything_else_asks(notes_cfg, tmp_path):
    reg = MCPRegistry().load(notes_cfg)
    try:
        se = set(side_effect_tools())
        assert "notes__add_note" in se                       # writes: always asks
        assert "notes__search_notes" not in se               # trusted + readOnlyHint
        assert "notes__word_count" not in se
    finally:
        reg.close()
    # The same server, untrusted: its readOnlyHint is only a claim, so every tool asks.
    untrusted = _config(tmp_path, {"notes": {"command": sys.executable, "args": [NOTES_SERVER],
                                             "env": {"NOTES_DIR": str(tmp_path)}}})
    reg = MCPRegistry().load(untrusted)
    try:
        assert {"notes__add_note", "notes__search_notes", "notes__word_count"} <= set(side_effect_tools())
    finally:
        reg.close()


def test_agent_gates_mcp_tool_and_uses_its_result(store, notes_cfg):
    registry.load(notes_cfg)
    asked = []

    def approver(run_id, call_id, name, args):
        asked.append(name)
        return Decision(True)

    res = Agent(store, MockLLM(default_demo_plan)).run_sync(
        "Save a note about MCP and find it again", require_approval=["*"], approver=approver)
    assert res["status"] == "done"
    assert asked == ["notes__add_note"]                     # search is trusted read-only
    assert "#1: Loop can call tools from MCP servers" in res["answer"]
    calls = [e["name"] for e in res["trace"] if e["type"] == "tool_call"]
    assert calls == ["notes__add_note", "notes__search_notes"]


def test_rejected_mcp_call_never_reaches_the_server(store, notes_cfg, tmp_path):
    registry.load(notes_cfg)
    res = Agent(store, MockLLM(default_demo_plan)).run_sync(
        "Save a note about MCP and find it again", require_approval=["*"],
        approver=lambda *a: Decision(False, "no notes today"))
    assert "declined saving the note" in res["answer"]
    assert not (tmp_path / "notes.json").exists()


# ── HTTP ───────────────────────────────────────────────────────────────────
def test_api_lists_tools_and_mcp_status_and_reloads(store, notes_cfg, monkeypatch):
    monkeypatch.setenv("MCP_CONFIG", notes_cfg)
    with TestClient(api.app) as client:
        tools = {t["name"]: t for t in client.get("/api/tools").json()}
        assert tools["run_code"]["source"] == "builtin" and tools["run_code"]["asks_first"]
        assert tools["notes__add_note"]["source"] == "mcp:notes" and tools["notes__add_note"]["asks_first"]
        assert tools["notes__search_notes"]["asks_first"] is False
        st = client.get("/api/mcp").json()
        assert st["config_path"] == notes_cfg and st["servers"][0]["tools"]
        cfg = client.get("/api/config").json()
        assert cfg["mcp_servers"] == 1 and "notes__add_note" in cfg["side_effect_tools"]
        # Reload re-reads the same file: same tools, freshly started server.
        pid = registry.servers["notes"].proc.pid
        st = client.post("/api/mcp/reload").json()
        assert st["servers"][0]["connected"] and registry.servers["notes"].proc.pid != pid
    assert "notes__add_note" not in TOOLS        # app shutdown stops servers


def test_reload_is_refused_while_a_call_waits_for_approval(store, notes_cfg, monkeypatch, live_server):
    from test_api import _events
    monkeypatch.setenv("MCP_CONFIG", notes_cfg)
    registry.load()
    with httpx.Client(base_url=live_server, timeout=20) as client:
        with client.stream("POST", "/run", json={"task": "Save a note about MCP",
                                                 "require_approval": ["*"]}) as resp:
            for ev in _events(resp):
                if ev["type"] == "approval_required":
                    r = client.post("/api/mcp/reload")
                    assert r.status_code == 409
                    client.post(f"/api/runs/{ev['run_id']}/approvals/{ev['call_id']}",
                                json={"approved": True})
                if ev["type"] == "done":
                    assert ev["status"] == "done"


from test_api import live_server  # noqa: E402,F401  (pytest fixture)


# ── Interop with the official MCP Python SDK (skipped if it is not installed) ─
def test_works_with_an_official_sdk_server(tmp_path):
    """A server built with the official MCP Python SDK (v2 `MCPServer`, or v1
    `FastMCP`) must work unchanged. CI installs the SDK so this always runs there."""
    try:
        import mcp.server.mcpserver  # noqa: F401
        header = "from mcp.server.mcpserver import MCPServer as Server"
    except ImportError:
        pytest.importorskip("mcp.server.fastmcp")
        header = "from mcp.server.fastmcp import FastMCP as Server"
    srv = tmp_path / "sdk_server.py"
    srv.write_text(header + textwrap.dedent('''
        mcp = Server("sdk-demo")

        @mcp.tool()
        def add(a: int, b: int) -> int:
            """Add two numbers."""
            return a + b

        mcp.run()
    '''))
    reg = MCPRegistry().load(_config(tmp_path, {"sdk": {"command": sys.executable, "args": [str(srv)],
                                                        "timeout": 20}}))
    try:
        assert not reg.errors, (reg.errors, list(reg.servers))
        assert sorted(TOOLS["sdk__add"].parameters["required"]) == ["a", "b"]
        assert TOOLS["sdk__add"].fn({"a": 2, "b": 40}) == "42"
        assert TOOLS["sdk__add"].side_effects        # untrusted server: asks first
    finally:
        reg.close()
