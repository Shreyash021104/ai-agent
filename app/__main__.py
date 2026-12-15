"""Entrypoint:

    python -m app api                 # HTTP API + chat UI
    python -m app run "your task"     # run the agent once in the terminal
    python -m app run --approve "..." # ask y/n before each side-effecting tool
    python -m app run --max-tokens 20000 --max-cost 0.05 "..."
                                      # stop the run if it goes over budget
    python -m app history [N]         # list the last N runs (default 10)
    python -m app usage [DAYS]        # tokens and cost over the last DAYS (default 30)
    python -m app show RUN_ID         # print one saved run's full trace
    python -m app sandbox             # where run_code runs, and what code can do there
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


def _terminal_approver(run_id: str, call_id: str, name: str, args: dict):
    from .agent import Decision
    print(f"  ? approve {name}({args})? [y/N/reason to reject] ", end="", flush=True)
    try:
        ans = input().strip()
    except EOFError:
        ans = ""
    if ans.lower() in ("y", "yes"):
        return Decision(True)
    return Decision(False, "" if ans.lower() in ("", "n", "no") else ans)


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]

    if cmd == "api":
        import uvicorn
        uvicorn.run("app.api:app", host=cfg.api_host, port=cfg.api_port, log_level="warning")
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
        args = [a for a in args if a != "--approve"]
        max_tokens = _pop_opt(args, "--max-tokens", int)
        max_cost = _pop_opt(args, "--max-cost", float)
        task = " ".join(args) or "compute 1+...+100 and save it to a file"
        store = Store(cfg.database_url); store.migrate()
        agent = Agent(store, default_llm())
        kw = {"require_approval": ["*"], "approver": _terminal_approver} if approve else {}
        kw["budget"] = Budget.resolve(max_tokens, max_cost)
        for ev in agent.run(task, **kw):
            t = ev["type"]
            if t == "start":
                print(f"  run {ev['run_id']}", flush=True)
            elif t == "approval":
                verdict = "approved" if ev["approved"] else f"rejected {ev['reason']}".strip()
                print(f"     ⚖ {verdict}", flush=True)
            elif t == "tool_call":
                print(f"  🔧 {ev['name']}({ev['args']})", flush=True)
            elif t == "tool_result":
                print(f"     → {ev['result']}", flush=True)
            elif t == "tool_error":
                print(f"     ✗ {ev['error']}", flush=True)
            elif t == "memory":
                print(f"  🧠 recalled {len(ev['recalled'])} memory(ies)", flush=True)
            elif t == "final":
                print(f"\n✅ {ev['answer']}", flush=True)
            elif t == "halted":
                print(f"\n⛔ {ev['reason']}", flush=True)
            elif t == "done":
                print(f"  💰 {_fmt_usage(ev.get('usage'))}", flush=True)
        store.close()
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
