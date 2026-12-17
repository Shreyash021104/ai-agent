"""HTTP API + chat UI. POST /run streams the agent's work as Server-Sent Events
so the UI shows each tool call and result live, not just the final answer.

Approval mode: when a run asks for approval, the stream emits an
`approval_required` event and the agent waits; the UI answers with
POST /api/runs/{run_id}/approvals/{call_id}. Every run is saved, and
GET /api/runs + GET /api/runs/{run_id} serve the history and full trace.

Editing and "always allow": the approval POST may carry edited `args` (checked
against the tool's schema; 400 if they do not fit) and `always: true` to stop
asking about that tool for the rest of the session (409 for run_code while code
is not isolated). GET /api/approval-rules lists the saved rules and
DELETE /api/approval-rules?session=..&tool=.. revokes one.

Cost control: every run reports tokens (and dollars, if prices are set) as it
goes, can be given a token or dollar budget, and GET /api/usage sums it up.

Sandbox: GET /api/sandbox says where model-written code runs, and
POST /api/sandbox/check probes it.

MCP tools: tools from the MCP servers in mcp.json (or MCP_CONFIG) are loaded at
startup. GET /api/tools lists every tool with where it comes from and whether it
asks first; GET /api/mcp shows each server's status; POST /api/mcp/reload
re-reads the config file and restarts the servers. In remote mode the API refuses requests that
come from the sandbox itself, so code running there cannot drive the agent
(for example approve its own tool calls).

Access control (app/auth.py): every request passes a Host check (DNS rebinding),
an Origin check for state-changing requests (cross-site requests), and, when
API_TOKEN is set, a token check. GET /api/auth says whether a login is needed,
POST /api/login {"token": ...} sets an HttpOnly session cookie, POST /api/logout
clears it, and GET /healthz is an unauthenticated liveness probe.

Memory you control: GET /api/memories lists or searches saved memories,
POST adds one, PATCH /api/memories/{id} edits, DELETE removes one, and
DELETE /api/memories?session=.. forgets in bulk (a filter or all=true is
required). GET /api/memories/preview shows what a task would recall."""
from __future__ import annotations

import json
import socket
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agent import (DEFAULT_SESSION, MAX_EDITED_ARGS_CHARS, Agent, always_allow_blocker,
                    memory_scope, resolve_approval_set)
from .approvals import ApprovalBroker
from .auth import COOKIE, SECURITY_HEADERS, policy as auth_policy
from .config import cfg
from .db import MAX_MEMORY_CHARS, Store
from .llm import default_llm
from .mcp import registry as mcp_registry
from .sandbox import SandboxError, get_sandbox, self_check
from .tools import ToolError, side_effect_tools, tool_catalog, validate_args
from .usage import Budget, Prices

PAGE = (Path(__file__).parent / "page.html").read_text()
_store: Store | None = None
broker = ApprovalBroker(cfg.approval_timeout_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _store
    _store = Store(cfg.database_url)
    _store.migrate()
    # Start configured MCP servers off the event loop (they are subprocesses).
    await run_in_threadpool(mcp_registry.load)
    yield
    await run_in_threadpool(mcp_registry.close)
    _store.close()


app = FastAPI(title="ai-agent", lifespan=lifespan)

_sandbox_ips: dict = {"at": 0.0, "ips": frozenset()}


def sandbox_client_ips() -> frozenset[str]:
    """IP addresses of the remote sandbox service (re-resolved every 30 s)."""
    if cfg.sandbox.strip().lower() != "remote" or not cfg.sandbox_url:
        return frozenset()
    now = time.monotonic()
    if now - _sandbox_ips["at"] > 30:
        from urllib.parse import urlparse
        host = urlparse(cfg.sandbox_url).hostname or ""
        try:
            ips = frozenset(ai[4][0] for ai in socket.getaddrinfo(host, None))
        except OSError:
            ips = _sandbox_ips["ips"]  # keep the last known answer
        # Never block loopback: that would lock out the local user.
        _sandbox_ips.update(at=now, ips=frozenset(i for i in ips
                                                  if not i.startswith("127.") and i != "::1"))
    return _sandbox_ips["ips"]


@app.middleware("http")
async def refuse_sandbox_callers(request: Request, call_next):
    client = request.client.host if request.client else ""
    if client and client in await run_in_threadpool(sandbox_client_ips):
        return JSONResponse({"detail": "requests from the code sandbox are not allowed"},
                            status_code=403)
    return await call_next(request)


@app.middleware("http")
async def access_control(request: Request, call_next):
    """Host, Origin and token checks for every request (see app/auth.py).
    Registered after the sandbox guard, so it runs first."""
    refused = auth_policy.refusal(request.method, request.url.path, request.headers)
    if refused:
        status, detail = refused
        resp = JSONResponse({"detail": detail}, status_code=status)
        if status == 401:
            resp.headers["WWW-Authenticate"] = 'Bearer realm="loop"'
    else:
        resp = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp


class LoginBody(BaseModel):
    token: str = Field(min_length=1, max_length=512)


class RunBody(BaseModel):
    task: str = Field(min_length=1, max_length=4000)
    session: str = Field(default="default", max_length=200)
    # Tool names needing a human "yes" first; ["*"] = all side-effecting tools.
    # Omit to use the server's REQUIRE_APPROVAL setting.
    require_approval: Optional[list[str]] = None
    # Budget for this run. Omit to use MAX_TOKENS_PER_RUN / MAX_COST_PER_RUN_USD;
    # 0 turns that cap off for this run.
    max_tokens: Optional[int] = Field(default=None, ge=0, le=100_000_000)
    max_cost_usd: Optional[float] = Field(default=None, ge=0, le=10_000)
    # Save this run's outcome as a memory? Omit for the REMEMBER_RUNS setting.
    remember: Optional[bool] = None


class DecisionBody(BaseModel):
    approved: bool
    reason: str = Field(default="", max_length=500)
    # Approve with these arguments instead of the ones the model proposed.
    args: Optional[dict] = None
    # Approve, and stop asking about this tool for the rest of the session.
    always: bool = False


def _check_uuid(run_id: str) -> str:
    try:
        return str(uuid.UUID(run_id))
    except ValueError:
        raise HTTPException(404, "run not found")


@app.get("/", response_class=HTMLResponse)
async def index():
    return PAGE


@app.get("/healthz")
async def healthz():
    """Liveness probe that needs no login (used by the Docker HEALTHCHECK)."""
    return {"ok": True}


def _authenticated(request: Request) -> bool:
    return auth_policy.token_ok(request.headers.get("authorization"),
                                request.cookies.get(COOKIE))


@app.get("/api/auth")
async def auth_status(request: Request):
    """Does this server need a login, and is this browser signed in?"""
    return {"required": auth_policy.required, "authenticated": _authenticated(request)}


@app.post("/api/login")
async def login(body: LoginBody, request: Request):
    client = request.client.host if request.client else "?"
    ok, err = auth_policy.check_login(client, body.token)
    if not ok:
        status = 429 if err and err.startswith("too many") else (400 if not auth_policy.required else 401)
        raise HTTPException(status, err)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, auth_policy.session_value(), httponly=True, samesite="strict",
                    secure=request.url.scheme == "https", path="/", max_age=30 * 24 * 3600)
    return resp


@app.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/api/config")
async def config():
    prices = Prices.from_config()
    return {"llm": "groq" if cfg.groq_api_key else "mock",
            "max_iterations": cfg.max_iterations,
            "circuit_breaker_threshold": cfg.circuit_breaker_threshold,
            "side_effect_tools": side_effect_tools(),
            "default_require_approval": sorted(resolve_approval_set(None)),
            "approval_timeout_seconds": cfg.approval_timeout_seconds,
            "model": cfg.groq_model if cfg.groq_api_key else "mock",
            "usage_estimated": not cfg.groq_api_key,
            "prices": ({"input_per_mtok": prices.input_per_mtok,
                        "output_per_mtok": prices.output_per_mtok} if prices.known else None),
            "default_budget": Budget.resolve().as_dict(),
            "default_session": DEFAULT_SESSION,
            # Tools that cannot be "always allowed" right now, and why.
            "always_allow_blocked": {t: r for t in side_effect_tools()
                                     if (r := always_allow_blocker(t))},
            "sandbox": _sandbox_info(),
            "tool_count": len(tool_catalog()),
            "access": auth_policy.describe(),
            "mcp_servers": len(mcp_registry.servers)}


def _sandbox_info() -> dict:
    try:
        return get_sandbox().describe()
    except SandboxError as e:
        return {"mode": cfg.sandbox, "isolated": False, "summary": f"misconfigured: {e}"}


@app.get("/api/sandbox")
def sandbox_info():
    return _sandbox_info()


@app.post("/api/sandbox/check")
def sandbox_check():
    """Run a probe inside the sandbox and report what model-written code can do."""
    try:
        sb = get_sandbox()
    except SandboxError as e:
        return {**_sandbox_info(), "ok": False, "checks": [], "error": str(e)}
    return self_check(sb)


@app.get("/api/tools")
def tools():
    """Every tool the model can call: built-in and MCP, and which ones ask first
    when approval is on ("*" = every side-effecting tool)."""
    gated = resolve_approval_set(None)
    return [{**t, "asks_first": t["side_effects"], "gated_by_default": t["name"] in gated}
            for t in tool_catalog()]


@app.get("/api/mcp")
def mcp_status():
    return mcp_registry.status()


@app.post("/api/mcp/reload")
def mcp_reload():
    """Re-read the MCP config file and restart its servers. The file path comes
    from the server's own settings, never from the request, so this endpoint
    cannot be used to start an arbitrary program."""
    if broker.pending(None):
        raise HTTPException(409, "a tool call is waiting for approval; decide it before reloading tools")
    mcp_registry.load()
    return mcp_registry.status()


@app.post("/run")
def run(body: RunBody):
    agent = Agent(_store, default_llm())
    budget = Budget.resolve(body.max_tokens, body.max_cost_usd)

    def stream():
        # Sync generator: Starlette pulls it from a worker thread, so the agent
        # can block inside broker.wait() without stalling the event loop.
        for ev in agent.run(body.task, session=body.session,
                            require_approval=body.require_approval,
                            approver=broker.wait, budget=budget, remember=body.remember):
            yield f"data: {json.dumps(jsonable_encoder(ev))}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


_GONE = "no pending approval for that run and call (already decided, timed out, or unknown)"


@app.post("/api/runs/{run_id}/approvals/{call_id}")
def decide(run_id: str, call_id: str, body: DecisionBody):
    run_id = _check_uuid(run_id)
    pending = broker.lookup(run_id, call_id)
    if pending is None:
        raise HTTPException(404, _GONE)
    args = None
    if body.args is not None:
        if not body.approved:
            raise HTTPException(400, "edited arguments only make sense when approving")
        if len(json.dumps(body.args)) > MAX_EDITED_ARGS_CHARS:
            raise HTTPException(400, f"edited arguments are larger than {MAX_EDITED_ARGS_CHARS} characters")
        try:
            args = validate_args(pending["name"], body.args)
        except ToolError as e:
            # The call is still waiting: the reviewer can fix the edit and try again.
            raise HTTPException(400, f"edited arguments rejected: {e}")
    if body.always:
        if not body.approved:
            raise HTTPException(400, "'always' can only be combined with an approval")
        blocker = always_allow_blocker(pending["name"])
        if blocker:
            raise HTTPException(409, f"cannot always allow {pending['name']}: {blocker}")
    if not broker.decide(run_id, call_id, body.approved, body.reason,
                         args=args, always=body.always):
        raise HTTPException(404, _GONE)
    return {"ok": True, "approved": body.approved, "edited": args is not None and args != pending["args"],
            "always": body.always}


@app.get("/api/approval-rules")
def approval_rules(session: Optional[str] = Query(None, max_length=200)):
    """Tools that run without asking, per session ("always allow" decisions)."""
    return jsonable_encoder(_store.list_rules(session))


@app.delete("/api/approval-rules")
def revoke_approval_rule(session: str = Query(..., max_length=200),
                         tool: str = Query(..., max_length=100)):
    if not _store.delete_rule(session, tool):
        raise HTTPException(404, "no such rule")
    return {"ok": True, "revoked": {"session": session, "tool": tool}}


@app.get("/api/approvals")
def pending_approvals(run_id: Optional[str] = None):
    return broker.pending(_check_uuid(run_id) if run_id else None)


@app.get("/api/runs")
def list_runs(limit: int = Query(20, ge=1, le=100), session: Optional[str] = None):
    return jsonable_encoder(_store.list_runs(limit=limit, session=session))


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    row = _store.get_run(_check_uuid(run_id))
    if row is None:
        raise HTTPException(404, "run not found")
    return jsonable_encoder(row)


@app.get("/api/usage")
def usage(days: int = Query(30, ge=1, le=3650), session: Optional[str] = None):
    """What the agent has cost: totals, per day, and the 5 most expensive runs."""
    return jsonable_encoder(_store.usage_summary(days=days, session=session))


class MemoryBody(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_MEMORY_CHARS)
    kind: Literal["fact", "preference", "task_outcome"] = "fact"
    # Which session recalls it; null = every session.
    session: Optional[str] = Field(default=None, max_length=200)


class MemoryEdit(BaseModel):
    text: Optional[str] = Field(default=None, min_length=1, max_length=MAX_MEMORY_CHARS)
    kind: Optional[Literal["fact", "preference", "task_outcome"]] = None


def _check_memory_id(memory_id: str) -> str:
    try:
        return str(uuid.UUID(memory_id))
    except ValueError:
        raise HTTPException(404, "memory not found")


def _session_filter(session: Optional[str], global_only: bool) -> Optional[str]:
    if global_only:
        return ""  # memories every session recalls
    return session


@app.get("/api/memories")
def memories(q: str = Query("", max_length=1000), session: Optional[str] = Query(None, max_length=200),
             global_only: bool = Query(False, alias="global"),
             kind: Optional[Literal["fact", "preference", "task_outcome"]] = None,
             limit: int = Query(50, ge=1, le=500)):
    """Saved memories, newest first, or ranked by similarity to q (an exact text
    match ranks first). Filter by session (?global=true = memories for every
    session) and kind."""
    return _store.list_memories(q=q, session=_session_filter(session, global_only),
                                kind=kind, limit=limit)


@app.get("/api/memories/stats")
def memories_stats():
    """How many memories each session has, by kind."""
    return {**_store.memory_stats(), "scope": memory_scope(), "remember_runs": cfg.remember_runs,
            "top_k": cfg.memory_top_k}


@app.get("/api/memories/preview")
def memories_preview(task: str = Query(..., min_length=1, max_length=4000),
                     session: str = Query(DEFAULT_SESSION, max_length=200)):
    """Exactly what a run with this task, in this session, would recall."""
    return _store.recall(task, top_k=cfg.memory_top_k, session=session, scope=memory_scope())


@app.post("/api/memories", status_code=201)
def add_memory(body: MemoryBody):
    """Teach the agent something (secrets are redacted before saving)."""
    return _store.remember(body.text, kind=body.kind, session=body.session or None,
                           metadata={"source": "user"})


@app.get("/api/memories/{memory_id}")
def get_memory(memory_id: str):
    m = _store.get_memory(_check_memory_id(memory_id))
    if m is None:
        raise HTTPException(404, "memory not found")
    return m


@app.patch("/api/memories/{memory_id}")
def edit_memory(memory_id: str, body: MemoryEdit):
    if body.text is None and body.kind is None:
        raise HTTPException(400, "nothing to change: send text and/or kind")
    m = _store.update_memory(_check_memory_id(memory_id), text=body.text, kind=body.kind)
    if m is None:
        raise HTTPException(404, "memory not found")
    return m


@app.delete("/api/memories/{memory_id}")
def delete_memory(memory_id: str):
    if not _store.delete_memory(_check_memory_id(memory_id)):
        raise HTTPException(404, "memory not found")
    return {"ok": True, "deleted": 1}


@app.delete("/api/memories")
def forget_memories(session: Optional[str] = Query(None, max_length=200),
                    global_only: bool = Query(False, alias="global"),
                    kind: Optional[Literal["fact", "preference", "task_outcome"]] = None,
                    everything: bool = Query(False, alias="all")):
    """Bulk forget. Needs a filter (session, global, kind) or all=true."""
    try:
        n = _store.forget(session=_session_filter(session, global_only), kind=kind,
                          everything=everything)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "deleted": n}
