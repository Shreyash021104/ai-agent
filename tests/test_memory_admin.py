"""Memory you control: what gets remembered, who recalls it, and the API, CLI
and redaction that let a user see, fix and forget memories."""
import subprocess
import sys
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import agent as agent_mod
from app.agent import Agent, should_not_remember
from app.api import app
from app.config import cfg
from app.llm import MockLLM
from app.mock_plans import default_demo_plan
from app.redact import MARK, redact


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _set_cfg(monkeypatch, **kw):
    monkeypatch.setattr(agent_mod, "cfg", replace(agent_mod.cfg, **kw))


# ── What gets remembered ────────────────────────────────────────────────────
def test_successful_run_is_remembered_with_its_run_id(store):
    out = Agent(store, MockLLM(default_demo_plan)).run_sync("compute 1..100 and save it", session="s1")
    ev = next(e for e in out["trace"] if e["type"] == "remembered")
    assert ev["saved"] is True
    mem = store.get_memory(ev["memory_id"])
    assert mem["run_id"] == out["run_id"] and mem["session"] == "s1"
    assert mem["kind"] == "task_outcome" and "5050" in mem["text"]


def test_halted_run_is_not_remembered_by_default(store):
    plan = [{"tool": "read_file", "args": {"path": "nope-missing.txt"}} for _ in range(6)]
    out = Agent(store, MockLLM(plan)).run_sync("loop on a failing tool", session="s1")
    assert out["status"] == "halted"
    ev = next(e for e in out["trace"] if e["type"] == "remembered")
    assert ev["saved"] is False and "halted" in ev["reason"]
    assert store.list_memories() == []


def test_remember_runs_all_keeps_failures(monkeypatch):
    _set_cfg(monkeypatch, remember_runs="all")
    assert should_not_remember("halted", None) is None
    _set_cfg(monkeypatch, remember_runs="off")
    assert "off" in should_not_remember("done", None)
    _set_cfg(monkeypatch, remember_runs="done")
    assert should_not_remember("over_budget", None)
    assert should_not_remember("done", None) is None
    # An explicit per-run choice wins over the setting.
    assert should_not_remember("done", False)
    assert should_not_remember("halted", True) is None


def test_per_run_opt_out(store):
    out = Agent(store, MockLLM(default_demo_plan)).run_sync("compute 1..100", session="s1",
                                                          remember=False)
    ev = next(e for e in out["trace"] if e["type"] == "remembered")
    assert ev["saved"] is False and "turned memory off" in ev["reason"]
    assert store.list_memories() == []


# ── Who recalls what ────────────────────────────────────────────────────────
def test_recall_is_scoped_to_the_session_plus_global(store, monkeypatch):
    store.remember("Alice's deploy key lives in vault path secret/alice", session="alice")
    store.remember("Deploy notes are in docs/deploy.md", session=None)
    hits = store.recall("where is the deploy key", top_k=5, session="bob", scope="session")
    texts = [h["text"] for h in hits]
    assert "Deploy notes are in docs/deploy.md" in texts
    assert not any("alice" in t.lower() for t in texts)
    # The old behaviour is still available.
    every = store.recall("where is the deploy key", top_k=5, session="bob", scope="all")
    assert any("alice" in h["text"].lower() for h in every)


def test_agent_run_does_not_recall_other_sessions(store, monkeypatch):
    _set_cfg(monkeypatch, memory_scope="session")
    store.remember("Task: compute the sum\nOutcome: 5050", kind="task_outcome", session="alice")
    out = Agent(store, MockLLM(default_demo_plan)).run_sync("compute the sum", session="bob")
    assert not any(e["type"] == "memory" for e in out["trace"])
    out = Agent(store, MockLLM(default_demo_plan)).run_sync("compute the sum", session="alice")
    assert any(e["type"] == "memory" for e in out["trace"])


# ── Secrets never reach memory ──────────────────────────────────────────────
@pytest.mark.parametrize("secret", [
    "gsk_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
    "ghp_" + "a" * 36,
    "sk-proj-" + "x" * 30,
    "AKIA" + "ABCDEFGHIJKLMNOP",
])
def test_known_key_formats_are_redacted(secret):
    out, n = redact(f"use {secret} to deploy")
    assert secret not in out and MARK in out and n == 1


def test_assignments_and_urls_are_redacted():
    out, n = redact("password = hunter22 and postgres://bob:pa55word@db:5432/x and Bearer abcdef123")
    assert "hunter22" not in out and "pa55word" not in out and "abcdef123" not in out
    assert n == 3
    # Ordinary text is left alone.
    plain = "used 357 tokens, over the 50-token budget; max_tokens=2000"
    assert redact(plain) == (plain, 0)


def test_remember_redacts_before_saving(store):
    m = store.remember("deploy with token=" + "q" * 20 + " please", session="s")
    assert "q" * 20 not in m["text"] and m["redacted"] == 1
    raw = store.get_memory(m["id"])
    assert "q" * 20 not in raw["text"]


# ── API ─────────────────────────────────────────────────────────────────────
def test_api_add_list_search_edit_delete(client):
    r = client.post("/api/memories", json={"text": "Reports go in the reports/ folder",
                                           "kind": "preference", "session": "work"})
    assert r.status_code == 201
    mid = r.json()["id"]
    client.post("/api/memories", json={"text": "The staging server is called kestrel"})

    assert [m["id"] for m in client.get("/api/memories?session=work").json()] == [mid]
    glob = client.get("/api/memories?global=true").json()
    assert len(glob) == 1 and glob[0]["session"] is None

    hits = client.get("/api/memories", params={"q": "kestrel"}).json()
    assert hits[0]["text"].endswith("kestrel") and hits[0]["score"] == 1.0

    r = client.patch(f"/api/memories/{mid}", json={"text": "Reports go in out/reports"})
    assert r.status_code == 200 and r.json()["updated_at"]
    # Edited text is re-embedded, so recall finds the new wording.
    prev = client.get("/api/memories/preview", params={"task": "where do reports go out", "session": "work"}).json()
    assert any("out/reports" in m["text"] for m in prev)

    assert client.delete(f"/api/memories/{mid}").json() == {"ok": True, "deleted": 1}
    assert client.get(f"/api/memories/{mid}").status_code == 404
    assert client.delete(f"/api/memories/{mid}").status_code == 404


def test_api_validation(client):
    assert client.post("/api/memories", json={"text": ""}).status_code == 422
    assert client.post("/api/memories", json={"text": "x", "kind": "weird"}).status_code == 422
    assert client.post("/api/memories", json={"text": "x" * 4001}).status_code == 422
    assert client.get("/api/memories/not-a-uuid").status_code == 404
    mid = client.post("/api/memories", json={"text": "x"}).json()["id"]
    assert client.patch(f"/api/memories/{mid}", json={}).status_code == 400


def test_bulk_forget_needs_a_filter(client, store):
    store.remember("a", session="one"); store.remember("b", session="one"); store.remember("c", session="two")
    assert client.delete("/api/memories").status_code == 400
    assert client.delete("/api/memories?session=one").json()["deleted"] == 2
    stats = client.get("/api/memories/stats").json()
    assert stats["total"] == 1 and stats["sessions"][0]["session"] == "two"
    assert client.delete("/api/memories?all=true").json()["deleted"] == 1


def test_run_stream_reports_saved_memory_and_honours_opt_out(client):
    body = {"task": "compute 1..100 and save it", "session": "api", "require_approval": []}
    text = client.post("/run", json=body).text
    assert '"type": "remembered"' in text and '"saved": true' in text
    text = client.post("/run", json={**body, "remember": False}).text
    assert '"saved": false' in text
    assert len(client.get("/api/memories?session=api").json()) == 1


def test_memory_routes_need_the_token_when_one_is_set(client, monkeypatch):
    from app import api
    from app.auth import Policy
    monkeypatch.setattr(api, "auth_policy", Policy(token="t" * 32, allowed_hosts=frozenset({"testserver"})))
    assert client.get("/api/memories").status_code == 401
    assert client.delete("/api/memories?all=true").status_code == 401
    ok = client.get("/api/memories", headers={"Authorization": "Bearer " + "t" * 32})
    assert ok.status_code == 200


# ── CLI ─────────────────────────────────────────────────────────────────────
def _cli(*args):
    return subprocess.run([sys.executable, "-m", "app", "memory", *args],
                          capture_output=True, text=True, timeout=60)


def test_cli_add_list_search_forget(store):
    r = _cli("add", "--session", "cli", "--kind", "preference", "Always answer in metric units")
    assert r.returncode == 0 and "saved" in r.stdout
    mid = r.stdout.split()[1]
    assert "metric" in _cli("cli").stdout
    assert "metric" in _cli("search", "metric").stdout
    assert _cli("forget", mid).stdout.strip() == "forgotten"
    assert _cli("forget", mid).returncode == 1
    _cli("add", "--session", "cli", "one"); _cli("add", "--session", "cli", "two")
    assert "forgot 2" in _cli("forget", "--session", "cli").stdout


def test_cross_site_page_cannot_wipe_memory(client, store):
    store.remember("keep me", session="s")
    r = client.delete("/api/memories?all=true", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert len(store.list_memories()) == 1
