"""End to end over HTTP: a streamed run pauses on an approval, a second request
decides it, the run finishes, and the history endpoints serve it back."""
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import api


@pytest.fixture
def live_server():
    """A real uvicorn server in a thread. (TestClient buffers a streamed body
    until it ends, which would deadlock a run that is waiting for approval.)"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    old_timeout = api.broker.timeout_seconds
    api.broker.timeout_seconds = 15          # never hang the suite on a bug
    yield f"http://127.0.0.1:{port}"
    api.broker.timeout_seconds = old_timeout
    server.should_exit = True
    t.join(5)


def _events(resp):
    for line in resp.iter_lines():
        if line.startswith("data:"):
            yield json.loads(line[5:])


def test_stream_pauses_for_approval_and_resumes(store, live_server):
    with httpx.Client(base_url=live_server, timeout=20) as client:
        seen = []
        with client.stream("POST", "/run", json={"task": "compute and save",
                                                 "require_approval": ["write_file"]}) as resp:
            assert resp.status_code == 200
            for ev in _events(resp):
                seen.append(ev)
                if ev["type"] == "approval_required":
                    # The agent is now blocked waiting; it shows up as pending.
                    pend = client.get("/api/approvals", params={"run_id": ev["run_id"]}).json()
                    assert [p["name"] for p in pend] == ["write_file"]
                    # Decide from another thread, the way a second browser request would.
                    t = threading.Thread(target=lambda e=ev: client.post(
                        f"/api/runs/{e['run_id']}/approvals/{e['call_id']}",
                        json={"approved": False, "reason": "not now"}))
                    t.start(); t.join(5)

        types = [e["type"] for e in seen]
        assert types[0] == "start" and types[-1] == "done"
        appr = next(e for e in seen if e["type"] == "approval")
        assert appr["approved"] is False and appr["reason"] == "not now"
        run_id = seen[0]["run_id"]

        runs = client.get("/api/runs").json()
        assert runs[0]["id"] == run_id and runs[0]["status"] == "done"
        full = client.get(f"/api/runs/{run_id}").json()
        assert any(e["type"] == "approval" for e in full["trace"])


def test_decide_unknown_call_is_404(store):
    with TestClient(api.app) as client:
        r = client.post("/api/runs/00000000-0000-0000-0000-000000000000/approvals/nope",
                        json={"approved": True})
        assert r.status_code == 404
        assert client.get("/api/runs/not-a-uuid").status_code == 404
        assert client.get("/api/runs/00000000-0000-0000-0000-000000000000").status_code == 404


def test_config_reports_side_effect_tools(store):
    with TestClient(api.app) as client:
        c = client.get("/api/config").json()
        assert set(c["side_effect_tools"]) == {"run_code", "write_file"}


def test_empty_task_is_rejected(store):
    with TestClient(api.app) as client:
        assert client.post("/run", json={"task": ""}).status_code == 422
