"""Human-in-the-loop approval gate + the run log (history/replay)."""
import os
import threading

import pytest

from app.agent import Agent, Decision, resolve_approval_set
from app.approvals import ApprovalBroker
from app.config import cfg
from app.llm import MockLLM
from app.mock_plans import default_demo_plan


def _always(approved, reason=""):
    calls = []

    def approver(run_id, call_id, name, args):
        calls.append(name)
        return Decision(approved, reason)
    approver.calls = calls
    return approver


def test_resolve_approval_set():
    assert resolve_approval_set("*") == {"run_code", "write_file"}
    assert resolve_approval_set(["write_file", "nope"]) == {"write_file"}
    assert resolve_approval_set("") == set()
    assert resolve_approval_set([]) == set()


def test_approved_calls_run_normally(store):
    approver = _always(True)
    r = Agent(store, MockLLM(default_demo_plan)).run_sync(
        "compute and save", require_approval=["*"], approver=approver)
    assert r["status"] == "done"
    # Only the side-effecting tools were gated; read_file ran without asking.
    assert approver.calls == ["run_code", "write_file"]
    assert os.path.exists(os.path.join(cfg.workspace_dir, "summary.txt"))
    assert "5050" in r["answer"]


def test_rejected_call_never_executes_and_model_is_told(store):
    def approver(run_id, call_id, name, args):
        return Decision(name != "write_file", "keep the workspace clean")

    r = Agent(store, MockLLM(default_demo_plan)).run_sync(
        "compute and save", require_approval=["*"], approver=approver)
    # The write never happened ...
    assert not os.path.exists(os.path.join(cfg.workspace_dir, "summary.txt"))
    # ... the trace records who decided what ...
    decisions = [(e["name"], e["approved"]) for e in r["trace"] if e["type"] == "approval"]
    assert decisions == [("run_code", True), ("write_file", False)]
    # ... and the model adapted instead of claiming success.
    assert r["status"] == "done"
    assert "declined" in r["answer"]


def test_rejections_do_not_trip_the_circuit_breaker(store):
    plan = [{"tool": "run_code", "args": {"code": "print(1)"}} for _ in range(4)] + [{"content": "ok"}]
    r = Agent(store, MockLLM(plan)).run_sync(
        "keep asking", require_approval=["run_code"], approver=_always(False))
    assert r["status"] == "done"            # 4 "no"s are guidance, not 4 failures
    assert not any(e["type"] == "halted" for e in r["trace"])


def test_gated_tool_without_approver_fails_closed(store):
    plan = [{"tool": "write_file", "args": {"path": "x.txt", "content": "hi"}}, {"content": "done"}]
    r = Agent(store, MockLLM(plan)).run_sync("write", require_approval=["write_file"])
    assert not os.path.exists(os.path.join(cfg.workspace_dir, "x.txt"))
    ev = next(e for e in r["trace"] if e["type"] == "approval")
    assert ev["approved"] is False and "no approver" in ev["reason"]


def test_broken_approver_fails_closed(store):
    def boom(*_):
        raise RuntimeError("approval service down")
    plan = [{"tool": "write_file", "args": {"path": "y.txt", "content": "hi"}}, {"content": "done"}]
    r = Agent(store, MockLLM(plan)).run_sync("write", require_approval=["*"], approver=boom)
    assert not os.path.exists(os.path.join(cfg.workspace_dir, "y.txt"))
    ev = next(e for e in r["trace"] if e["type"] == "approval")
    assert ev["approved"] is False and "approval service down" in ev["reason"]


def test_approval_mode_off_by_default(store):
    r = Agent(store, MockLLM(default_demo_plan)).run_sync("compute and save")
    assert not any(e["type"] == "approval_required" for e in r["trace"])


# ── Broker ─────────────────────────────────────────────────────────────────
def test_broker_delivers_decision_to_waiting_thread():
    b = ApprovalBroker(timeout_seconds=5)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("d", b.wait("r1", "c1", "run_code", {})))
    t.start()
    for _ in range(100):
        if b.pending():
            break
        threading.Event().wait(0.01)
    assert b.pending()[0]["call_id"] == "c1"
    assert b.decide("r1", "c1", False, "nope") is True
    t.join(2)
    assert out["d"] == Decision(False, "nope")
    assert b.pending() == []
    assert b.decide("r1", "c1", True) is False       # already gone


def test_broker_times_out_closed():
    b = ApprovalBroker(timeout_seconds=0.05)
    d = b.wait("r1", "c1", "write_file", {})
    assert d.approved is False and "timed out" in d.reason


def test_broker_unknown_call_is_refused():
    assert ApprovalBroker().decide("r", "missing", True) is False


# ── Run log ────────────────────────────────────────────────────────────────
def test_every_run_is_saved_with_its_trace(store):
    r = Agent(store, MockLLM(default_demo_plan)).run_sync(
        "compute and save", session="s9", require_approval=["write_file"], approver=_always(True))
    row = store.get_run(r["run_id"])
    assert row["status"] == "done"
    assert row["iterations"] == 3
    assert row["answer"] == r["answer"]
    assert [e["type"] for e in row["trace"]] == [e["type"] for e in r["trace"]]
    listed = store.list_runs(session="s9")
    assert listed[0]["id"] == row["id"] and listed[0]["approvals"] == 1


def test_halted_run_is_saved_as_halted(store):
    plan = [{"tool": "read_file", "args": {"path": "missing.txt"}} for _ in range(5)]
    r = Agent(store, MockLLM(plan)).run_sync("fail")
    assert store.get_run(r["run_id"])["status"] == "halted"


def test_abandoned_stream_is_recorded(store):
    gen = Agent(store, MockLLM(default_demo_plan)).run("compute and save")
    start = next(gen)
    next(gen)          # consume one more event, then the "client" goes away
    gen.close()
    row = store.get_run(start["run_id"])
    assert row["status"] == "abandoned"


@pytest.mark.parametrize("limit", [1, 2])
def test_list_runs_is_newest_first_and_limited(store, limit):
    for t in ("first", "second", "third"):
        Agent(store, MockLLM([{"content": t}])).run_sync(t)
    rows = store.list_runs(limit=limit)
    assert len(rows) == limit and rows[0]["task"] == "third"
