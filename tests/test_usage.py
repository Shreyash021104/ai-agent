"""Cost control: token and cost accounting per run, the budget guardrail, and
the usage summary (store, HTTP API and Groq usage parsing)."""
import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from app import api
from app import usage as usage_mod
from app.agent import Agent, Decision
from app.config import cfg
from app.llm import GroqLLM, MockLLM, parse_usage
from app.mock_plans import default_demo_plan
from app.usage import Budget, Prices, RunUsage, Usage, estimate_tokens


# ── Pure accounting ─────────────────────────────────────────────────────────
def test_estimate_tokens_is_about_four_chars_per_token():
    assert estimate_tokens("abcd" * 10) == 10
    assert estimate_tokens("") == 1                      # never zero
    assert estimate_tokens({"a": 1}) == estimate_tokens(json.dumps({"a": 1}))


def test_prices_turn_tokens_into_dollars():
    p = Prices(input_per_mtok=0.5, output_per_mtok=2.0)
    assert p.cost(1_000_000, 0) == pytest.approx(0.5)
    assert p.cost(200_000, 100_000) == pytest.approx(0.1 + 0.2)
    # No prices: cost is unknown, never a guessed number.
    assert Prices().cost(1000, 1000) is None


def test_run_usage_adds_up_and_flags_estimates():
    u = RunUsage(prices=Prices(1.0, 1.0))
    u.add(Usage(100, 20))
    u.add(Usage(50, 5, estimated=True))
    u.add(None)                                          # provider said nothing
    d = u.as_dict()
    assert (d["input_tokens"], d["output_tokens"], d["total_tokens"]) == (150, 25, 175)
    assert d["model_calls"] == 3 and d["estimated"] is True
    assert d["cost_usd"] == pytest.approx(175 / 1_000_000)


def test_budget_over_reports_tokens_and_dollars():
    u = RunUsage(prices=Prices(1_000_000.0, 1_000_000.0))   # $1 per token, easy maths
    u.add(Usage(3, 2))
    assert u.over(Budget(max_tokens=5)) is None              # equal is still inside
    assert "over the 4-token budget" in u.over(Budget(max_tokens=4))
    assert "over the $4.0000 budget" in u.over(Budget(max_cost_usd=4.0))
    # A dollar cap with no prices cannot be checked, so it never fires.
    assert RunUsage().over(Budget(max_cost_usd=0.000001)) is None


def test_budget_resolve_per_run_overrides_and_zero_turns_off(monkeypatch):
    monkeypatch.setattr(usage_mod, "cfg", type(cfg)(max_tokens_per_run=1000, max_cost_per_run_usd="0.5"))
    assert Budget.resolve() == Budget(1000, 0.5)
    assert Budget.resolve(max_tokens=200) == Budget(200, 0.5)
    assert Budget.resolve(max_tokens=0, max_cost_usd=0) == Budget(None, None)


def test_parse_groq_usage_block():
    u = parse_usage({"prompt_tokens": 812, "completion_tokens": 37, "total_tokens": 849})
    assert (u.input_tokens, u.output_tokens, u.estimated) == (812, 37, False)
    assert parse_usage(None) is None
    assert parse_usage({"prompt_tokens": "x"}) is None


def test_groq_client_reads_usage_from_response():
    """GroqLLM against a fake HTTP transport: real usage numbers come through."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hi", "tool_calls": None}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128}})
    llm = GroqLLM.__new__(GroqLLM)
    llm.client = httpx.Client(base_url="https://example.invalid", transport=httpx.MockTransport(handler))
    a = llm.chat([{"role": "user", "content": "hi"}], [])
    assert a.content == "hi"
    assert (a.usage.input_tokens, a.usage.output_tokens, a.usage.estimated) == (120, 8, False)


# ── The agent loop ──────────────────────────────────────────────────────────
def test_every_model_reply_emits_usage_and_run_is_saved_with_totals(store):
    r = Agent(store, MockLLM(default_demo_plan)).run_sync("compute and save",
                                                          budget=Budget())
    usage_events = [e for e in r["trace"] if e["type"] == "usage"]
    assert len(usage_events) == 4                         # 3 tool turns + final answer
    totals = [e["total_tokens"] for e in usage_events]
    assert totals == sorted(totals) and totals[0] > 0     # running total only goes up
    assert r["usage"]["total_tokens"] == totals[-1]
    assert r["usage"]["estimated"] is True                # mock model: estimate, and says so

    row = store.get_run(r["run_id"])
    assert row["input_tokens"] + row["output_tokens"] == totals[-1]
    assert row["usage_estimated"] is True
    assert row["cost_usd"] is None                        # no prices configured in tests


def test_token_budget_stops_before_running_proposed_tools(store):
    # Every reply "costs" 100 tokens; the model would keep writing files forever.
    plan = [{"tool": "write_file", "args": {"path": f"f{i}.txt", "content": "x"},
             "usage": {"input": 90, "output": 10}} for i in range(10)]
    r = Agent(store, MockLLM(plan)).run_sync("spam files", budget=Budget(max_tokens=250))

    assert r["status"] == "over_budget"
    assert "over the 250-token budget" in r["answer"]
    # Replies 1 and 2 (200 tokens) ran their tools; reply 3 (300) went over and its
    # write never happened.
    written = sorted(f for f in os.listdir(cfg.workspace_dir) if f.endswith(".txt"))
    assert written == ["f0.txt", "f1.txt"]
    halted = next(e for e in r["trace"] if e["type"] == "halted")
    assert halted["budget_exceeded"] is True and halted["usage"]["total_tokens"] == 300
    assert store.get_run(r["run_id"])["status"] == "over_budget"


def test_final_answer_that_crosses_budget_is_kept(store):
    # Going over on the LAST reply: nothing left to stop, so the answer stands.
    plan = [{"content": "all done", "usage": {"input": 500, "output": 10}}]
    r = Agent(store, MockLLM(plan)).run_sync("one shot", budget=Budget(max_tokens=100))
    assert r["status"] == "done" and r["answer"] == "all done"


def test_dollar_budget_uses_configured_prices(store, monkeypatch):
    monkeypatch.setattr(usage_mod, "cfg", type(cfg)(price_input_per_mtok="1000000",
                                                    price_output_per_mtok="1000000"))
    plan = [{"tool": "read_file", "args": {"path": "nope.txt"}, "usage": {"input": 2, "output": 1}}
            for _ in range(5)]
    r = Agent(store, MockLLM(plan)).run_sync("cost cap", budget=Budget(max_cost_usd=5.0))
    assert r["status"] == "over_budget"
    assert "$6.0000, over the $5.0000 budget" in r["answer"]
    assert float(store.get_run(r["run_id"])["cost_usd"]) == pytest.approx(6.0)


def test_budget_wins_over_pending_approval(store):
    """Over budget means the gated call is never even offered for approval."""
    asked = []

    def approver(*a):
        asked.append(a)
        return Decision(True)
    plan = [{"tool": "run_code", "args": {"code": "print(1)"}, "usage": {"input": 999, "output": 1}}]
    r = Agent(store, MockLLM(plan)).run_sync("x", require_approval=["*"], approver=approver,
                                             budget=Budget(max_tokens=10))
    assert r["status"] == "over_budget" and asked == []


# ── Store + HTTP ────────────────────────────────────────────────────────────
def test_usage_summary_and_history_columns(store):
    a = Agent(store, MockLLM([{"content": "a", "usage": {"input": 100, "output": 10}}]))
    a.run_sync("cheap", budget=Budget())
    b = Agent(store, MockLLM([{"tool": "read_file", "args": {"path": "x"},
                               "usage": {"input": 400, "output": 50}}]))
    b.run_sync("pricey", budget=Budget(max_tokens=100))

    s = store.usage_summary(days=7)
    assert s["runs"] == 2 and s["total_tokens"] == 560 and s["avg_tokens_per_run"] == 280
    assert s["over_budget_runs"] == 1 and s["cost_usd"] is None and s["unpriced_runs"] == 2
    assert [r["task"] for r in s["top_runs"]] == ["pricey", "cheap"]
    assert sum(d["tokens"] for d in s["by_day"]) == 560

    runs = store.list_runs()
    assert {r["task"]: r["total_tokens"] for r in runs} == {"cheap": 110, "pricey": 450}


def test_migration_upgrades_an_old_runs_table(store):
    """A database from 1.0.0 (no usage columns) is upgraded in place."""
    with store.pool.connection() as conn:
        for col in ("input_tokens", "output_tokens", "cost_usd", "usage_estimated"):
            conn.execute(f"ALTER TABLE runs DROP COLUMN IF EXISTS {col}")
    store.migrate()
    with store.pool.connection() as conn:
        cols = {r["column_name"] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='runs'").fetchall()}
    assert {"input_tokens", "output_tokens", "cost_usd", "usage_estimated"} <= cols


def test_api_usage_endpoint_config_and_budget_validation(store):
    with TestClient(api.app) as client:
        c = client.get("/api/config").json()
        assert c["usage_estimated"] is True and c["prices"] is None
        assert set(c["default_budget"]) == {"max_tokens", "max_cost_usd"}

        # Negative budgets are rejected up front.
        assert client.post("/run", json={"task": "x", "max_tokens": -1}).status_code == 422

        # A tiny budget over HTTP: the stream ends with an over_budget run.
        with client.stream("POST", "/run", json={"task": "compute", "max_tokens": 50,
                                                 "require_approval": []}) as resp:
            evs = [json.loads(l[5:]) for l in resp.iter_lines() if l.startswith("data:")]
        assert evs[-1]["type"] == "done" and evs[-1]["status"] == "over_budget"
        assert any(e["type"] == "usage" for e in evs)

        u = client.get("/api/usage", params={"days": 1}).json()
        assert u["runs"] == 1 and u["over_budget_runs"] == 1 and u["total_tokens"] > 50
        assert client.get("/api/runs").json()[0]["total_tokens"] == u["total_tokens"]
        assert client.get("/api/usage", params={"days": 0}).status_code == 422
