"""Sandboxes for model-written code: process, docker and remote, the self check,
and the API guard that stops code in the sandbox from calling the agent's API."""
import dataclasses
import os
import socket
import subprocess
import threading

import pytest
from fastapi.testclient import TestClient

from app import api, tools
from app.config import cfg
from app.sandbox import (DockerSandbox, ExecResult, ProcessSandbox, RemoteSandbox,
                         SandboxError, get_sandbox, self_check)
from app.sandbox_server import serve
from app.tools import ToolError, run_code

DOCKER_IMAGE = os.getenv("LOOP_TEST_DOCKER_IMAGE", "")


# ── selection ──────────────────────────────────────────────────────────────
def test_default_is_process_and_says_it_is_not_isolated():
    sb = get_sandbox("process")
    assert isinstance(sb, ProcessSandbox)
    d = sb.describe()
    assert d["mode"] == "process" and d["isolated"] is False
    assert "network" in d["summary"]


def test_unknown_mode_and_remote_without_url_are_errors():
    with pytest.raises(SandboxError, match="unknown SANDBOX"):
        get_sandbox("vm")
    if not cfg.sandbox_url:
        with pytest.raises(SandboxError, match="SANDBOX_URL"):
            get_sandbox("remote")


# ── process ────────────────────────────────────────────────────────────────
def test_process_self_check_reports_the_gaps_honestly(tmp_path):
    sb = ProcessSandbox(str(tmp_path / "ws"))
    os.makedirs(sb.workdir)
    r = self_check(sb)
    assert r["error"] is None
    by = {c["name"]: c for c in r["checks"]}
    assert by["No secrets in environment"]["ok"]
    assert by["Workspace is usable"]["ok"]
    # The parent of the workspace is writable for a plain process: not isolated.
    assert not by["Cannot write outside the workspace"]["ok"]
    assert r["ok"] is False


# ── docker (command shape; a real run when an image is available) ─────────
def test_docker_command_locks_the_container_down(tmp_path):
    sb = DockerSandbox(str(tmp_path), "python:3.12-slim", memory="128m", pids=32)
    cmd = sb.command("loop-sbx-test")
    joined = " ".join(cmd)
    for flag in ("--network none", "--read-only", "--cap-drop ALL",
                 "--security-opt no-new-privileges", "--pids-limit 32", "--memory 128m", "--rm"):
        assert flag in joined, flag
    assert f"{os.path.realpath(tmp_path)}:/workspace:rw" in cmd
    user = cmd[cmd.index("--user") + 1]
    assert not user.startswith("0:"), "sandbox must never run as root"
    # Code goes in on stdin, never on the command line; no server env leaks in.
    assert cmd[-4:] == ["python:3.12-slim", "python", "-I", "-"]
    assert not any(e.startswith(("GROQ_API_KEY", "DATABASE_URL")) for e in cmd)


def test_docker_missing_binary_is_a_clear_error(tmp_path):
    sb = DockerSandbox(str(tmp_path), "img", docker_bin="definitely-not-docker-xyz")
    with pytest.raises(SandboxError, match="not installed"):
        sb.run("print(1)", 5)


@pytest.mark.skipif(not DOCKER_IMAGE, reason="set LOOP_TEST_DOCKER_IMAGE to run against Docker")
def test_docker_sandbox_is_isolated_for_real(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    os.chmod(ws, 0o777)  # the container user may differ from ours
    sb = DockerSandbox(str(ws), DOCKER_IMAGE)
    assert sb.run("print(6 * 7)", 60).stdout.strip() == "42"
    r = self_check(sb, timeout=60)
    assert r["error"] is None, r
    assert r["ok"], [c for c in r["checks"] if not c["ok"]]
    # A runaway snippet is stopped and its container removed.
    res = sb.run("import time; time.sleep(60)", 3)
    assert res.timed_out
    import time
    for _ in range(20):  # removal can take a moment to show up in `docker ps`
        left = subprocess.run(["docker", "ps", "-aq", "--filter", "name=loop-sbx-"],
                              capture_output=True, text=True).stdout.strip()
        if not left:
            break
        time.sleep(0.5)
    assert left == ""


# ── remote (the compose sandbox service, run in-process here) ─────────────
@pytest.fixture
def sandbox_service(tmp_path):
    def start(token=""):
        srv = serve("127.0.0.1", 0, str(tmp_path), token)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}", tmp_path
    started = []
    yield start
    for s in started:
        s.shutdown()
        s.server_close()


def test_remote_sandbox_runs_code_in_the_workspace(sandbox_service):
    url, ws = sandbox_service()
    sb = RemoteSandbox(url)
    res = sb.run("open('out.txt','w').write('hi'); print('ok')", 10)
    assert res.stdout.strip() == "ok" and res.returncode == 0
    assert (ws / "out.txt").read_text() == "hi"
    err = sb.run("raise SystemExit(3)", 10)
    assert err.returncode == 3


def test_remote_sandbox_timeout(sandbox_service):
    url, _ = sandbox_service()
    assert RemoteSandbox(url).run("import time; time.sleep(30)", 1).timed_out


def test_remote_sandbox_token(sandbox_service):
    url, _ = sandbox_service(token="s3cret")
    with pytest.raises(SandboxError, match="401"):
        RemoteSandbox(url).run("print(1)", 5)
    with pytest.raises(SandboxError, match="401"):
        RemoteSandbox(url, "wrong").run("print(1)", 5)
    assert RemoteSandbox(url, "s3cret").run("print(1)", 5).stdout.strip() == "1"


def test_remote_sandbox_rejects_bad_requests(sandbox_service):
    import httpx
    url, _ = sandbox_service()
    assert httpx.post(url + "/run", content=b"not json",
                      headers={"content-type": "application/json"}).status_code == 400
    assert httpx.post(url + "/run", json={"timeout": 1}).status_code == 400
    assert httpx.post(url + "/nope", json={}).status_code == 404
    assert httpx.get(url + "/health").json() == {"ok": True}
    with pytest.raises(SandboxError, match="larger than"):
        RemoteSandbox(url).run("x" * 70_000, 5)


def test_remote_sandbox_unreachable_is_a_clear_error():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(SandboxError, match="unreachable"):
        RemoteSandbox(f"http://127.0.0.1:{port}").run("print(1)", 2)


# ── run_code goes through the configured sandbox ───────────────────────────
class _Fake:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def run(self, code, timeout):
        self.calls.append(code)
        if self.error:
            raise self.error
        return self.result


def test_run_code_uses_the_sandbox(monkeypatch):
    fake = _Fake(ExecResult("from sandbox\n", "", 0))
    monkeypatch.setattr(tools, "get_sandbox", lambda: fake)
    assert run_code({"code": "print(1)"}) == "from sandbox"
    assert fake.calls == ["print(1)"]


def test_run_code_sandbox_failure_and_timeout_become_tool_errors(monkeypatch):
    monkeypatch.setattr(tools, "get_sandbox", lambda: _Fake(error=SandboxError("daemon down")))
    with pytest.raises(ToolError, match="sandbox: daemon down"):
        run_code({"code": "print(1)"})
    monkeypatch.setattr(tools, "get_sandbox", lambda: _Fake(ExecResult("", "", -1, timed_out=True)))
    with pytest.raises(ToolError, match="timed out"):
        run_code({"code": "print(1)"})


# ── API ────────────────────────────────────────────────────────────────────
def test_api_reports_and_checks_the_sandbox():
    with TestClient(api.app) as c:
        info = c.get("/api/sandbox").json()
        assert info["mode"] == cfg.sandbox and "summary" in info
        assert c.get("/api/config").json()["sandbox"]["mode"] == cfg.sandbox
        r = c.post("/api/sandbox/check").json()
        assert {"ok", "checks", "error"} <= set(r)
        assert any(ch["name"] == "No secrets in environment" for ch in r["checks"])


def test_api_refuses_requests_from_the_sandbox(monkeypatch):
    with TestClient(api.app) as c:
        monkeypatch.setattr(api, "sandbox_client_ips", lambda: frozenset({"testclient"}))
        r = c.post("/api/runs/00000000-0000-0000-0000-000000000000/approvals/x",
                   json={"approved": True})
        assert r.status_code == 403
        assert c.get("/api/config").status_code == 403
        monkeypatch.setattr(api, "sandbox_client_ips", lambda: frozenset())
        assert c.get("/api/config").status_code == 200


def test_sandbox_ips_resolved_only_in_remote_mode(monkeypatch):
    api._sandbox_ips.update(at=0.0, ips=frozenset())
    monkeypatch.setattr(api, "cfg", dataclasses.replace(cfg, sandbox="process"))
    assert api.sandbox_client_ips() == frozenset()
    monkeypatch.setattr(api, "cfg", dataclasses.replace(
        cfg, sandbox="remote", sandbox_url="http://10.9.8.7:8096"))
    assert api.sandbox_client_ips() == frozenset({"10.9.8.7"})
    # Loopback is never blocked, so a local user cannot lock themselves out.
    api._sandbox_ips.update(at=0.0, ips=frozenset())
    monkeypatch.setattr(api, "cfg", dataclasses.replace(
        cfg, sandbox="remote", sandbox_url="http://127.0.0.1:8096"))
    assert api.sandbox_client_ips() == frozenset()
    api._sandbox_ips.update(at=0.0, ips=frozenset())
