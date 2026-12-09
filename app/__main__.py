"""Entrypoint:

    python -m app api                 # HTTP API + chat UI
    python -m app run "your task"     # run the agent once in the terminal
    python -m app run --approve "..." # ask y/n before each side-effecting tool
    python -m app history [N]         # list the last N runs (default 10)
    python -m app show RUN_ID         # print one saved run's full trace
    python -m app migrate             # create schema
"""
from __future__ import annotations

import sys

from .config import cfg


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
        args = sys.argv[2:]
        approve = "--approve" in args
        args = [a for a in args if a != "--approve"]
        task = " ".join(args) or "compute 1+...+100 and save it to a file"
        store = Store(cfg.database_url); store.migrate()
        agent = Agent(store, default_llm())
        kw = {"require_approval": ["*"], "approver": _terminal_approver} if approve else {}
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
        store.close()
    elif cmd == "history":
        from .db import Store
        store = Store(cfg.database_url); store.migrate()
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        for r in store.list_runs(limit=n):
            print(f"{r['created_at']:%Y-%m-%d %H:%M}  {r['status']:<9} "
                  f"{r['iterations']:>2} tools  {r['id']}  {r['task'][:60]}")
        store.close()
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
