"""Entrypoint:

    python -m app api                 # HTTP API + chat UI
    python -m app token               # print a new random API_TOKEN (login for the API/UI)
    python -m app run "your task"     # run the agent once in the terminal
    python -m app run --approve "..." # ask y/n before each side-effecting tool
    python -m app run --approve --session work "..."
                                      # y / n / a (always allow in this session) / e (edit args)
    python -m app run --max-tokens 20000 --max-cost 0.05 "..."
                                      # stop the run if it goes over budget
    python -m app history [N]         # list the last N runs (default 10)
    python -m app usage [DAYS]        # tokens and cost over the last DAYS (default 30)
    python -m app show RUN_ID         # print one saved run's full trace
    python -m app rules [SESSION]     # tools that run without asking ("always allow")
    python -m app rules revoke SESSION TOOL
    python -m app memory [SESSION]    # saved memories (newest first)
    python -m app memory search QUERY # memories ranked by similarity
    python -m app memory add [--session S] [--kind fact|preference] TEXT
    python -m app memory forget ID    # delete one memory
    python -m app memory forget --session S   # delete a session's memories
    python -m app run --no-remember "..."     # don't save this run as a memory
    python -m app sandbox             # where run_code runs, and what code can do there
    python -m app tools               # every tool, incl. MCP servers from mcp.json
    python -m app migrate             # create schema
"""
from __future__ import annotations

import sys

from .config import cfg


def _fmt_usage(u: dict | None) -> str:
    """'1,234 tokens (estimated) · $0.0012': cost only when prices are set."""
    if not u:
        return "no usage recorded"
    out = f"{u.get('total_tokens', 0):,} tokens"
    if u.get("estimated"):
        out += " (estimated)"
    if u.get("cost_usd") is not None:
        out += f" · ${u['cost_usd']:.4f}"
    return out


def _pop_opt(args: list[str], name: str, cast):
    """Remove `--name VALUE` (or `--name=VALUE`) from args and return VALUE."""
    for i, a in enumerate(args):
        if a == name or a.startswith(name + "="):
            if "=" in a:
                raw = a.split("=", 1)[1]
                del args[i]
            else:
                if i + 1 >= len(args):
                    sys.exit(f"{name} needs a value")
                raw = args[i + 1]
                del args[i:i + 2]
            try:
                return cast(raw)
            except ValueError:
                sys.exit(f"{name}: not a number: {raw!r}")
    return None


def _memory_cmd(rest: list[str]) -> None:
    from .db import Store
    store = Store(cfg.database_url); store.migrate()
    try:
        sub = rest[0] if rest else "list"
        if sub == "search":
            if len(rest) < 2:
                sys.exit("usage: python -m app memory search QUERY")
            rows = store.list_memories(q=" ".join(rest[1:]), limit=20)
        elif sub == "add":
            args = rest[1:]
            session = _pop_opt(args, "--session", str)
            kind = _pop_opt(args, "--kind", str) or "fact"
            if kind not in ("fact", "preference", "task_outcome"):
                sys.exit("--kind must be fact, preference or task_outcome")
            if not args:
                sys.exit("usage: python -m app memory add [--session S] [--kind K] TEXT")
            m = store.remember(" ".join(args), kind=kind, session=session, metadata={"source": "user"})
            note = f" ({m['redacted']} secret(s) redacted)" if m["redacted"] else ""
            print(f"saved {m['id']} for {'session ' + session if session else 'every session'}{note}")
            return
        elif sub == "forget":
            args = rest[1:]
            session = _pop_opt(args, "--session", str)
            if session is not None:
                print(f"forgot {store.forget(session=session)} memory(ies) in session {session!r}")
                return
            if len(args) != 1:
                sys.exit("usage: python -m app memory forget ID | --session S")
            import uuid
            try:
                mid = str(uuid.UUID(args[0]))
            except ValueError:
                sys.exit("not a memory id")
            ok = store.delete_memory(mid)
            print("forgotten" if ok else "no such memory")
            sys.exit(0 if ok else 1)
        else:
            session = None if sub == "list" else sub
            rows = store.list_memories(session=session, limit=50)
        if not rows:
            print("no memories")
        for m in rows:
            score = f"{m['score']:.2f} " if "score" in m else ""
            where = m["session"] if m["session"] is not None else "(all)"
            text = m["text"].replace("\n", " / ")
            print(f"{score}{m['created_at'][:16]}  {m['kind']:<12} {where:<12} {m['id']}  {text[:70]}")
    finally:
        store.close()


def _ask(prompt: str) -> str:
    print(prompt, end="", flush=True)
    try:
        return input().strip()
    except EOFError:
        return ""


def _terminal_approver(run_id: str, call_id: str, name: str, args: dict):
    """y = run once, a = always allow this tool in this session, e = edit the
    arguments (as JSON) then run, anything else = reject (text = the reason)."""
    import json
    from .agent import Decision, always_allow_blocker
    blocked = always_allow_blocker(name)
    opts = "y/N/e" + ("" if blocked else "/a")
    while True:
        ans = _ask(f"  ? approve {name}({json.dumps(args)})? [{opts}/reason to reject] ")
        low = ans.lower()
        if low in ("y", "yes"):
            return Decision(True)
        if low in ("a", "always"):
            if blocked:
                print(f"     can't always allow: {blocked}", flush=True)
                continue
            return Decision(True, always=True)
        if low in ("e", "edit"):
            raw = _ask("    new arguments as JSON (empty = cancel): ")
            if not raw:
                continue
            try:
                new = json.loads(raw)
            except ValueError as e:
                print(f"     not valid JSON: {e}", flush=True)
                continue
            return Decision(True, args=new)
        return Decision(False, "" if low in ("", "n", "no") else ans)


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]

    if cmd == "api":
        import uvicorn
        from .auth import bind_problem, is_loopback, policy
        problem = bind_problem(cfg.api_host, policy)
        if problem:
            sys.exit(f"error: {problem}")
        where = "localhost" if is_loopback(cfg.api_host) else cfg.api_host
        print(f"Loop API on http://{where}:{cfg.api_port} · "
              + ("login: API_TOKEN required" if policy.required
                 else "no login: answers requests addressed to localhost only"), flush=True)
        uvicorn.run("app.api:app", host=cfg.api_host, port=cfg.api_port, log_level="warning")
    elif cmd == "token":
        from .auth import generate_token
        print(generate_token())
    elif cmd == "migrate":
        from .db import Store
        s = Store(cfg.database_url); s.migrate(); s.close()
        print("schema applied")
    elif cmd == "run":
        from .agent import Agent
        from .db import Store
        from .llm import default_llm
        from .usage import Budget
        args = sys.argv[2:]
        approve = "--approve" in args
        no_remember = "--no-remember" in args
        args = [a for a in args if a not in ("--approve", "--no-remember")]
        max_tokens = _pop_opt(args, "--max-tokens", int)
        max_cost = _pop_opt(args, "--max-cost", float)
        session = _pop_opt(args, "--session", str)
        task = " ".join(args) or "compute 1+...+100 and save it to a file"
        store = Store(cfg.database_url); store.migrate()
        from .mcp import registry as mcp_registry
        mcp_registry.load()
        for name, err in mcp_registry.errors.items():
            print(f"  ⚠ MCP {name}: {err}", flush=True)
        agent = Agent(store, default_llm())
        kw = {"require_approval": ["*"], "approver": _terminal_approver} if approve else {}
        kw["budget"] = Budget.resolve(max_tokens, max_cost)
        if no_remember:
            kw["remember"] = False
        for ev in agent.run(task, session, **kw):
            t = ev["type"]
            if t == "start":
                print(f"  run {ev['run_id']}", flush=True)
            elif t == "approval":
                if ev.get("auto"):
                    verdict = f"auto-approved ({ev['reason']})"
                elif ev["approved"]:
                    verdict = "approved" + (f" with edited args {ev['args']}" if ev.get("edited") else "")
                    if ev.get("always"):
                        verdict += "; always allowed in this session from now on"
                    if ev.get("always_refused"):
                        verdict += f" (not always: {ev['always_refused']})"
                else:
                    verdict = f"rejected {ev['reason']}".strip()
                print(f"     ⚖ {verdict}", flush=True)
            elif t == "tool_call":
                print(f"  🔧 {ev['name']}({ev['args']})", flush=True)
            elif t == "tool_result":
                print(f"     → {ev['result']}", flush=True)
            elif t == "tool_error":
                print(f"     ✗ {ev['error']}", flush=True)
            elif t == "memory":
                print(f"  🧠 recalled {len(ev['recalled'])} memory(ies)", flush=True)
                for m in ev["recalled"]:
                    print(f"     ({m['score']}) {m['id'][:8]}  {m['text'][:70]!r}", flush=True)
            elif t == "remembered":
                if ev["saved"]:
                    print(f"  🧠 saved as memory {ev['memory_id']} "
                          f"(python -m app memory forget {ev['memory_id']} to undo)", flush=True)
                else:
                    print(f"  🧠 not saved as a memory: {ev['reason']}", flush=True)
            elif t == "final":
                print(f"\n✅ {ev['answer']}", flush=True)
            elif t == "halted":
                print(f"\n⛔ {ev['reason']}", flush=True)
            elif t == "done":
                print(f"  💰 {_fmt_usage(ev.get('usage'))}", flush=True)
        mcp_registry.close()
        store.close()
    elif cmd == "tools":
        from .mcp import registry as mcp_registry
        from .tools import tool_catalog
        mcp_registry.load()
        st = mcp_registry.status()
        print(f"MCP config: {st['config_path'] or 'none (create mcp.json, see mcp.example.json)'}")
        if st["config_error"]:
            print(f"  ✗ {st['config_error']}")
        for s in st["servers"]:
            if s["error"]:
                print(f"  ✗ {s['name']}: {s['error']}")
            else:
                who = (s["server_info"] or {}).get("name", "?")
                print(f"  ✓ {s['name']} ({who}, {'trusted' if s['trusted'] else 'untrusted'}): "
                      f"{len(s['tools'])} tool(s)")
        for name, why in st["skipped"].items():
            print(f"  skipped {name}: {why}")
        print()
        for t in tool_catalog():
            ask = "asks first" if t["side_effects"] else "runs freely"
            print(f"{t['name']:<32} {t['source']:<14} {ask:<12} {t['description'][:70]}")
        mcp_registry.close()
    elif cmd == "history":
        from .db import Store
        store = Store(cfg.database_url); store.migrate()
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        for r in store.list_runs(limit=n):
            cost = f"${r['cost_usd']:.4f}" if r["cost_usd"] is not None else "-"
            print(f"{r['created_at']:%Y-%m-%d %H:%M}  {r['status']:<11} "
                  f"{r['iterations']:>2} tools {r['total_tokens']:>8,} tok {cost:>9}  "
                  f"{r['id']}  {r['task'][:50]}")
        store.close()
    elif cmd == "usage":
        from .db import Store
        store = Store(cfg.database_url); store.migrate()
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 30
        u = store.usage_summary(days=days)
        store.close()
        est = " (includes estimates from the keyless mock model)" if u["estimated"] else ""
        print(f"Last {u['days']} days: {u['runs']} runs, {u['total_tokens']:,} tokens{est}")
        print(f"  input {u['input_tokens']:,} · output {u['output_tokens']:,} · "
              f"average {u['avg_tokens_per_run']:,} tokens per run")
        if u["cost_usd"] is None:
            print("  cost: unknown (set PRICE_INPUT_PER_MTOK and PRICE_OUTPUT_PER_MTOK)")
        else:
            gap = f" ({u['unpriced_runs']} runs had no prices set)" if u["unpriced_runs"] else ""
            print(f"  cost: ${u['cost_usd']:.4f}{gap}")
        if u["over_budget_runs"]:
            print(f"  {u['over_budget_runs']} run(s) were stopped by a budget")
        for r in u["top_runs"]:
            print(f"  top: {r['total_tokens']:>8,} tok  {r['status']:<11} {r['task'][:60]}")
    elif cmd == "rules":
        from .db import Store
        store = Store(cfg.database_url); store.migrate()
        rest = sys.argv[2:]
        if rest[:1] == ["revoke"]:
            if len(rest) != 3:
                store.close(); sys.exit("usage: python -m app rules revoke SESSION TOOL")
            ok = store.delete_rule(rest[1], rest[2]); store.close()
            print("revoked" if ok else "no such rule"); sys.exit(0 if ok else 1)
        rules = store.list_rules(rest[0] if rest else None); store.close()
        if not rules:
            print("no 'always allow' rules: every gated tool call asks first")
        for r in rules:
            print(f"{r['created_at']:%Y-%m-%d %H:%M}  session={r['session']}  tool={r['tool']}")
    elif cmd == "memory":
        _memory_cmd(sys.argv[2:])
    elif cmd == "sandbox":
        from .sandbox import SandboxError, get_sandbox, self_check
        try:
            sb = get_sandbox()
        except SandboxError as e:
            sys.exit(f"sandbox misconfigured: {e}")
        print(f"SANDBOX={sb.name}: {sb.summary()}")
        r = self_check(sb)
        if r["error"]:
            print(f"  could not run the check: {r['error']}")
            sys.exit(2)
        for c in r["checks"]:
            print(f"  {'PASS' if c['ok'] else 'FAIL'}  {c['name']}: {c['detail']}")
        print("isolated: yes" + ("" if r["usable"] else " (see the workspace warning above)")
              if r["ok"] else
              "isolated: NO. Use SANDBOX=docker (or docker compose) before running untrusted tasks.")
        sys.exit(0 if r["ok"] else 1)
    elif cmd == "show":
        import json
        from .db import Store
        store = Store(cfg.database_url)
        row = store.get_run(sys.argv[2]) if len(sys.argv) > 2 else None
        store.close()
        if not row:
            print("run not found"); sys.exit(1)
        print(json.dumps(row, indent=2, default=str))
    else:
        print(f"unknown command: {cmd}")
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
