"""Editing a tool call's arguments before approving it, and "always allow this
tool in this session" rules (saved, revocable, refused for unisolated code)."""
import os

import httpx
import pytest

from app import agent as agent_mod
from app.agent import Agent, Decision, always_allow_blocker
from app.approvals import ApprovalBroker
from app.config import cfg
from app.llm import MockLLM
from app.mock_plans import default_demo_plan
from app.tools import ToolError, validate_args

from test_api import _events, live_server  # noqa: F401  (pytest fixture)


def _ws(name):
    return os.path.join(cfg.workspace_dir, name)


class _Isolated:
    """Stands in for an isolated sandbox (Docker / compose) in unit tests."""
    isolated = True


# ── Argument validation ────────────────────────────────────────────────────
def test_validate_args_accepts_a_well_formed_edit():
    assert validate_args("write_file", {"path": "a.txt", "content": "x"}) == {"path": "a.txt", "content": "x"}


@pytest.mark.parametrize("args, msg", [
    ("not a dict", "JSON object"),
    ({"path": "a.txt"}, "missing required argument(s) for write_file: content"),
    ({"path": "a.txt", "content": "x", "mode": "a"}, "unknown argument(s) for write_file: mode"),
    ({"path": 5, "content": "x"}, "'path' of write_file must be a string"),
])
def test_validate_args_rejects_bad_edits(args, msg):
    with pytest.raises(ToolError, match=msg.replace("(", r"\(").replace(")", r"\)")):
        validate_args("write_file", args)


def test_validate_args_unknown_tool():
    with pytest.raises(ToolError, match="unknown tool"):
        validate_args("delete_everything", {})


# ── Editing in the agent loop ──────────────────────────────────────────────
def test_edited_arguments_are_what_runs_and_the_model_is_told(store):
    seen_messages = []

    def plan(messages):
        seen_messages[:] = messages
        if not any(m.get("role") == "tool" for m in messages):
            return {"tool": "write_file", "args": {"path": "draft.txt", "content": "v1"}}
        return {"content": "ok"}

    def approver(run_id, call_id, name, args):
        return Decision(True, args={"path": "final.txt", "content": "v2"})

    r = Agent(store, MockLLM(plan)).run_sync("write", require_approval=["write_file"],
                                             approver=approver)
    assert r["status"] == "done"
    assert not os.path.exists(_ws("draft.txt"))
    assert open(_ws("final.txt")).read() == "v2"
    appr = next(e for e in r["trace"] if e["type"] == "approval")
    assert appr["edited"] is True and appr["args"] == {"path": "final.txt", "content": "v2"}
    tool_msg = next(m for m in seen_messages if m.get("role") == "tool")
    assert "edited the arguments" in tool_msg["content"] and "final.txt" in tool_msg["content"]


def test_invalid_edit_is_treated_as_a_rejection(store):
    plan = [{"tool": "write_file", "args": {"path": "a.txt", "content": "hi"}}, {"content": "done"}]
    r = Agent(store, MockLLM(plan)).run_sync(
        "write", require_approval=["write_file"],
        approver=lambda *a: Decision(True, args={"path": "a.txt", "content": "x", "rm": True}))
    assert not os.path.exists(_ws("a.txt"))
    appr = next(e for e in r["trace"] if e["type"] == "approval")
    assert appr["approved"] is False and "edited arguments were invalid" in appr["reason"]


def test_unchanged_edit_is_not_flagged_as_edited(store):
    plan = [{"tool": "write_file", "args": {"path": "same.txt", "content": "hi"}}, {"content": "done"}]
    r = Agent(store, MockLLM(plan)).run_sync(
        "write", require_approval=["write_file"],
        approver=lambda *a: Decision(True, args={"path": "same.txt", "content": "hi"}))
    appr = next(e for e in r["trace"] if e["type"] == "approval")
    assert appr["approved"] is True and "edited" not in appr


# ── Always allow ───────────────────────────────────────────────────────────
def test_always_allow_stops_asking_in_that_session_only(store):
    calls = []

    def approver(run_id, call_id, name, args):
        calls.append(name)
        return Decision(True, always=True)

    a = Agent(store, MockLLM(default_demo_plan))
    first = a.run_sync("compute and save", session="work", require_approval=["write_file"],
                       approver=approver)
    assert calls == ["write_file"]
    assert next(e for e in first["trace"] if e["type"] == "approval")["always"] is True
    assert [(r["session"], r["tool"]) for r in store.list_rules("work")] == [("work", "write_file")]

    # Same session: no question, and the trace says why it ran.
    second = a.run_sync("compute and save", session="work", require_approval=["write_file"],
                        approver=approver)
    assert calls == ["write_file"]
    assert not any(e["type"] == "approval_required" for e in second["trace"])
    auto = next(e for e in second["trace"] if e["type"] == "approval")
    assert auto["auto"] is True and auto["approved"] is True and "'work'" in auto["reason"]

    # Another session still asks.
    a.run_sync("compute and save", session="other", require_approval=["write_file"],
               approver=approver)
    assert calls == ["write_file", "write_file"]


def test_revoked_rule_asks_again(store):
    store.add_rule("s", "write_file")
    assert store.delete_rule("s", "write_file") is True
    assert store.delete_rule("s", "write_file") is False
    asked = []
    plan = [{"tool": "write_file", "args": {"path": "r.txt", "content": "x"}}, {"content": "done"}]
    Agent(store, MockLLM(plan)).run_sync(
        "w", session="s", require_approval=["write_file"],
        approver=lambda *a: asked.append(a[2]) or Decision(True))
    assert asked == ["write_file"]


def test_always_allow_run_code_is_refused_when_code_is_not_isolated(store):
    # Tests run with the default SANDBOX=process, which is not isolated.
    assert "not isolated" in always_allow_blocker("run_code")
    assert always_allow_blocker("write_file") is None
    plan = [{"tool": "run_code", "args": {"code": "print(2+2)"}}, {"content": "done"}]
    r = Agent(store, MockLLM(plan)).run_sync(
        "c", session="s", require_approval=["run_code"],
        approver=lambda *a: Decision(True, always=True))
    appr = next(e for e in r["trace"] if e["type"] == "approval")
    assert appr["approved"] is True and "not isolated" in appr["always_refused"]
    assert next(e for e in r["trace"] if e["type"] == "tool_result")["result"] == "4"
    assert store.list_rules("s") == []      # this call ran once; nothing was saved
    req = next(e for e in r["trace"] if e["type"] == "approval_required")
    assert "not isolated" in req["always_blocked"]


def test_saved_run_code_rule_is_ignored_once_isolation_is_gone(store):
    store.add_rule("s", "run_code")       # e.g. saved while running under docker compose
    asked = []
    plan = [{"tool": "run_code", "args": {"code": "print(1)"}}, {"content": "done"}]
    r = Agent(store, MockLLM(plan)).run_sync(
        "c", session="s", require_approval=["run_code"],
        approver=lambda *a: asked.append(a[2]) or Decision(False))
    assert asked == ["run_code"]
    req = next(e for e in r["trace"] if e["type"] == "approval_required")
    assert "rule ignored" in req["note"]


def test_always_allow_run_code_works_when_isolated(store, monkeypatch):
    monkeypatch.setattr(agent_mod, "get_sandbox", lambda: _Isolated())
    plan = [{"tool": "run_code", "args": {"code": "print(1)"}}, {"content": "done"}]
    Agent(store, MockLLM(plan)).run_sync("c", session="s", require_approval=["run_code"],
                                         approver=lambda *a: Decision(True, always=True))
    assert [r["tool"] for r in store.list_rules("s")] == ["run_code"]


def test_rejection_ignores_always_and_edits():
    b = ApprovalBroker(timeout_seconds=1)
    import threading
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("d", b.wait("r", "c", "write_file", {})))
    t.start()
    for _ in range(100):
        if b.lookup("r", "c"):
            break
        threading.Event().wait(0.01)
    assert b.lookup("r", "c")["name"] == "write_file"
    assert b.decide("r", "c", False, "no", args={"path": "x", "content": ""}, always=True)
    t.join(2)
    assert out["d"] == Decision(False, "no", args=None, always=False)
    assert b.lookup("r", "c") is None


# ── Over HTTP ──────────────────────────────────────────────────────────────
def test_http_edit_always_list_and_revoke(store, live_server):  # noqa: F811
    with httpx.Client(base_url=live_server, timeout=20) as client, \
         httpx.Client(base_url=live_server, timeout=20) as side:
        assert "run_code" in client.get("/api/config").json()["always_allow_blocked"]
        codes = []
        body = {"task": "compute and save", "session": "http", "require_approval": ["write_file"]}
        with client.stream("POST", "/run", json=body) as resp:
            for ev in _events(resp):
                if ev["type"] == "approval_required":
                    url = f"/api/runs/{ev['run_id']}/approvals/{ev['call_id']}"
                    # A bad edit is refused, and the call keeps waiting ...
                    codes.append(side.post(url, json={"approved": True,
                                                      "args": {"path": "x.txt"}}).status_code)
                    # ... so the reviewer can fix it, approve, and always allow.
                    ok = side.post(url, json={"approved": True, "always": True,
                                              "args": {"path": "edited.txt", "content": "5050"}})
                    codes.append(ok.status_code)
                    assert ok.json()["edited"] is True
        assert codes == [400, 200]
        assert os.path.exists(_ws("edited.txt")) and not os.path.exists(_ws("summary.txt"))

        rules = client.get("/api/approval-rules", params={"session": "http"}).json()
        assert [r["tool"] for r in rules] == ["write_file"]

        with client.stream("POST", "/run", json=body) as resp:
            seen = list(_events(resp))
        assert not any(e["type"] == "approval_required" for e in seen)
        assert any(e["type"] == "approval" and e.get("auto") for e in seen)

        q = {"session": "http", "tool": "write_file"}
        assert client.delete("/api/approval-rules", params=q).status_code == 200
        assert client.delete("/api/approval-rules", params=q).status_code == 404
        assert client.get("/api/approval-rules", params={"session": "http"}).json() == []


def test_http_always_allow_run_code_is_409_when_not_isolated(store, live_server):  # noqa: F811
    with httpx.Client(base_url=live_server, timeout=20) as client, \
         httpx.Client(base_url=live_server, timeout=20) as side:
        codes, details = [], []
        body = {"task": "compute and save", "session": "h2", "require_approval": ["run_code"]}
        with client.stream("POST", "/run", json=body) as resp:
            for ev in _events(resp):
                if ev["type"] == "approval_required":
                    url = f"/api/runs/{ev['run_id']}/approvals/{ev['call_id']}"
                    r = side.post(url, json={"approved": True, "always": True})
                    codes.append(r.status_code); details.append(r.json()["detail"])
                    codes.append(side.post(url, json={"approved": False, "always": True}).status_code)
                    big = {"code": "print(1)  # " + "a" * 30_000}
                    codes.append(side.post(url, json={"approved": True, "args": big}).status_code)
                    codes.append(side.post(url, json={"approved": True}).status_code)
        assert codes == [409, 400, 400, 200]
        assert "not isolated" in details[0]
        assert client.get("/api/approval-rules", params={"session": "h2"}).json() == []
