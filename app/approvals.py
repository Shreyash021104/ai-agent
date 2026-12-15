"""In-process approval broker: lets an HTTP request decide a tool call that a
running agent is waiting on.

How it fits together:
  1. The agent reaches a gated tool call and calls `broker.wait(run_id, call_id)`.
     That registers a pending request and blocks the agent's worker thread.
  2. The UI got an `approval_required` event over the stream and shows
     Approve / Reject buttons.
  3. The button POSTs to /api/runs/{run_id}/approvals/{call_id}, which calls
     `broker.decide(...)`. That stores the decision and wakes the waiting thread.
  4. If nobody decides within the timeout, the call is treated as rejected
     (fail closed): an unattended agent never runs a risky tool by default.

This is deliberately single-process (a dict + threading.Event). Running several
API workers would need a shared store (Postgres LISTEN/NOTIFY or Redis); that is
noted in the README's scaling section.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .agent import Decision


@dataclass
class _Pending:
    run_id: str
    call_id: str
    name: str
    args: dict
    created: float = field(default_factory=time.time)
    event: threading.Event = field(default_factory=threading.Event)
    decision: Optional[Decision] = None


class ApprovalBroker:
    def __init__(self, timeout_seconds: float = 300.0):
        self.timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str], _Pending] = {}

    def wait(self, run_id: str, call_id: str, name: str, args: dict) -> Decision:
        """Block until a decision arrives or the timeout passes (then reject)."""
        p = _Pending(run_id, call_id, name, args)
        with self._lock:
            self._pending[(run_id, call_id)] = p
        try:
            if p.event.wait(self.timeout_seconds) and p.decision is not None:
                return p.decision
            return Decision(False, f"no decision within {self.timeout_seconds:g}s (timed out)")
        finally:
            with self._lock:
                self._pending.pop((run_id, call_id), None)

    def lookup(self, run_id: str, call_id: str) -> Optional[dict]:
        """The undecided call waiting on (run_id, call_id), or None."""
        with self._lock:
            p = self._pending.get((run_id, call_id))
            if p is None or p.decision is not None:
                return None
            return {"run_id": p.run_id, "call_id": p.call_id, "name": p.name, "args": p.args}

    def decide(self, run_id: str, call_id: str, approved: bool, reason: str = "", *,
               args: Optional[dict] = None, always: bool = False) -> bool:
        """Record a decision. Returns False if nothing is waiting on that call
        (unknown id, already decided, or timed out). `args` replaces the call's
        arguments (an edit; the agent validates it again), `always` asks the agent
        to stop asking about this tool for the rest of the session."""
        with self._lock:
            p = self._pending.get((run_id, call_id))
            if p is None or p.decision is not None:
                return False
            p.decision = Decision(bool(approved), reason.strip()[:500],
                                  args=args if approved else None,
                                  always=bool(always and approved))
        p.event.set()
        return True

    def pending(self, run_id: Optional[str] = None) -> list[dict]:
        with self._lock:
            items = list(self._pending.values())
        return [{"run_id": p.run_id, "call_id": p.call_id, "name": p.name,
                 "args": p.args, "waiting_seconds": round(time.time() - p.created, 1)}
                for p in items if p.decision is None and (run_id is None or p.run_id == run_id)]
