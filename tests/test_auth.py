"""Access control: DNS rebinding (Host), cross-site requests (Origin), and the
optional API token with its login cookie."""
import os
import subprocess
import sys
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import api, auth
from app.auth import Policy, bind_problem, host_name, is_loopback

TOKEN = "t" * 20 + "-correct-horse"


@pytest.fixture
def use_policy(monkeypatch):
    """Swap the API's policy for one test."""
    def _use(**kw):
        p = Policy(**kw)
        monkeypatch.setattr(api, "auth_policy", p)
        return p
    return _use


def _client(base="http://localhost"):
    return TestClient(api.app, base_url=base)


# ── pure checks ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,name", [("Example.COM:8095", "example.com"), ("[::1]:8095", "::1"),
                                      ("127.0.0.1", "127.0.0.1"), ("::1", "::1"), ("", "")])
def test_host_name(raw, name):
    assert host_name(raw) == name


@pytest.mark.parametrize("h,ok", [("localhost", True), ("127.0.0.1", True), ("127.9.9.9", True),
                                  ("[::1]:80", True), ("app.localhost", True),
                                  ("0.0.0.0", False), ("192.168.1.5", False),
                                  ("localhost.attacker.example", False), ("attacker.example", False)])
def test_is_loopback(h, ok):
    assert is_loopback(h) is ok


def test_origin_must_match_host():
    p = Policy(allowed_origins=frozenset({"https://ui.example"}))
    assert p.origin_ok(None, "localhost:8095")
    assert p.origin_ok("http://localhost:8095", "localhost:8095")
    assert p.origin_ok("https://ui.example", "localhost:8095")
    assert not p.origin_ok("http://localhost:9999", "localhost:8095")
    assert not p.origin_ok("http://attacker.example", "localhost:8095")
    assert not p.origin_ok("null", "localhost:8095")


def test_short_token_is_refused_and_bind_rules(monkeypatch):
    assert "too short" in Policy(token="abc").problem()
    assert bind_problem("127.0.0.1", Policy()) is None
    assert bind_problem("::1", Policy()) is None
    monkeypatch.setattr(auth, "cfg", replace(auth.cfg, allow_no_auth=False))
    msg = bind_problem("0.0.0.0", Policy())
    assert msg and "API_TOKEN" in msg
    assert bind_problem("0.0.0.0", Policy(token=TOKEN)) is None
    assert "too short" in bind_problem("0.0.0.0", Policy(token="abc"))
    monkeypatch.setattr(auth, "cfg", replace(auth.cfg, allow_no_auth=True))
    assert bind_problem("0.0.0.0", Policy()) is None


def test_cli_refuses_public_bind_without_token():
    env = {k: v for k, v in os.environ.items() if k not in ("API_TOKEN", "ALLOW_NO_AUTH")}
    env.update(API_HOST="0.0.0.0", API_PORT="1")
    r = subprocess.run([sys.executable, "-m", "app", "api"], env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode != 0 and "refusing to listen on 0.0.0.0" in r.stderr
    tok = subprocess.run([sys.executable, "-m", "app", "token"], capture_output=True, text=True, timeout=60)
    assert tok.returncode == 0 and len(tok.stdout.strip()) >= 40


def test_generated_tokens_are_long_and_unique():
    a, b = auth.generate_token(), auth.generate_token()
    assert a != b and len(a) >= 40 and Policy(token=a).problem() is None


# ── no token: localhost only ─────────────────────────────────────────────
def test_rebinding_host_is_refused_without_token(store, use_policy):
    use_policy()
    with _client() as c:
        assert c.get("/api/config").status_code == 200
        r = c.get("/api/config", headers={"host": "attacker.example:8095"})
        assert r.status_code == 403 and "not allowed" in r.json()["detail"]
        # The run endpoint, which can execute code, is refused the same way.
        r = c.post("/run", json={"task": "compute and save", "require_approval": []},
                   headers={"host": "attacker.example:8095"})
        assert r.status_code == 403


def test_allowed_hosts_extends_the_list(store, use_policy):
    use_policy(allowed_hosts=frozenset({"loop.lan"}))
    with _client() as c:
        assert c.get("/api/config", headers={"host": "loop.lan:8095"}).status_code == 200
        assert c.get("/api/config", headers={"host": "other.lan"}).status_code == 403


def test_cross_site_post_is_refused(store, use_policy):
    use_policy()
    with _client() as c:
        r = c.post("/api/mcp/reload", headers={"origin": "http://attacker.example"})
        assert r.status_code == 403 and "cross-site" in r.json()["detail"]
        r = c.delete("/api/approval-rules", params={"session": "s", "tool": "run_code"},
                     headers={"origin": "http://attacker.example"})
        assert r.status_code == 403
        # The page's own origin is fine; reads are never Origin-checked.
        assert c.post("/api/mcp/reload", headers={"origin": "http://localhost"}).status_code == 200
        assert c.get("/api/tools", headers={"origin": "http://attacker.example"}).status_code == 200


def test_security_headers_on_every_response(store, use_policy):
    use_policy()
    with _client() as c:
        for r in (c.get("/"), c.get("/api/config"), c.get("/x", headers={"host": "evil"})):
            assert r.headers["x-frame-options"] == "DENY"
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert r.headers["x-content-type-options"] == "nosniff"


def test_auth_status_without_token(store, use_policy):
    use_policy()
    with _client() as c:
        assert c.get("/api/auth").json() == {"required": False, "authenticated": True}
        assert c.post("/api/login", json={"token": "anything-at-all"}).status_code == 400


# ── with a token ─────────────────────────────────────────────────────────
def test_token_required_for_api_but_not_for_page(store, use_policy):
    use_policy(token=TOKEN)
    with _client("http://loop.example.com") as c:   # any host name works with a token
        assert c.get("/").status_code == 200        # the page carries the login form
        assert c.get("/healthz").json() == {"ok": True}
        assert c.get("/api/auth").json() == {"required": True, "authenticated": False}
        for method, path in [("GET", "/api/config"), ("GET", "/api/runs"), ("GET", "/api/memories"),
                             ("POST", "/run"), ("POST", "/api/sandbox/check"),
                             ("POST", "/api/runs/00000000-0000-0000-0000-000000000000/approvals/x")]:
            r = c.request(method, path, json={"task": "x", "approved": True})
            assert r.status_code == 401, path
            assert r.headers["www-authenticate"].startswith("Bearer")


def test_bearer_token(store, use_policy):
    use_policy(token=TOKEN)
    with _client() as c:
        assert c.get("/api/config", headers={"authorization": f"Bearer {TOKEN}"}).status_code == 200
        assert c.get("/api/config", headers={"authorization": f"bearer {TOKEN}"}).status_code == 200
        assert c.get("/api/config", headers={"authorization": "Bearer wrong-token-xxxxxxxx"}).status_code == 401
        assert c.get("/api/config", headers={"authorization": TOKEN}).status_code == 401
        cfg = c.get("/api/config", headers={"authorization": f"Bearer {TOKEN}"}).json()
        assert cfg["access"]["token_required"] is True


def test_login_sets_cookie_and_logout_clears_it(store, use_policy):
    p = use_policy(token=TOKEN)
    with _client() as c:
        assert c.post("/api/login", json={"token": "nope-nope-nope-nope"}).status_code == 401
        r = c.post("/api/login", json={"token": TOKEN})
        assert r.status_code == 200
        sc = r.headers["set-cookie"].lower()
        assert "httponly" in sc and "samesite=strict" in sc
        assert TOKEN.lower() not in sc                       # the cookie is not the token
        assert c.cookies.get(auth.COOKIE) == p.session_value()
        assert c.get("/api/auth").json()["authenticated"] is True
        assert c.get("/api/runs").status_code == 200
        c.post("/api/logout")
        assert c.get("/api/runs").status_code == 401


def test_changing_the_token_ends_old_sessions(store, use_policy):
    use_policy(token=TOKEN)
    with _client() as c:
        c.post("/api/login", json={"token": TOKEN})
        assert c.get("/api/runs").status_code == 200
        use_policy(token=TOKEN + "-rotated")
        assert c.get("/api/runs").status_code == 401


def test_failed_logins_are_rate_limited(store, use_policy):
    use_policy(token=TOKEN)
    with _client() as c:
        codes = [c.post("/api/login", json={"token": f"bad-{i}"}).status_code for i in range(auth.LOGIN_MAX_FAILURES)]
        assert set(codes) == {401}
        # Even the right token is refused until the window passes.
        r = c.post("/api/login", json={"token": TOKEN})
        assert r.status_code == 429 and "too many" in r.json()["detail"]


def test_login_is_origin_checked(store, use_policy):
    use_policy(token=TOKEN)
    with _client() as c:
        r = c.post("/api/login", json={"token": TOKEN}, headers={"origin": "http://attacker.example"})
        assert r.status_code == 403


def test_operator_can_pin_host_names_with_a_token(store, use_policy):
    use_policy(token=TOKEN, allowed_hosts=frozenset({"loop.example.com"}))
    h = {"authorization": f"Bearer {TOKEN}"}
    with _client() as c:
        assert c.get("/api/config", headers={**h, "host": "loop.example.com"}).status_code == 200
        assert c.get("/api/config", headers={**h, "host": "other.example.com"}).status_code == 403
