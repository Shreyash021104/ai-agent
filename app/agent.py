"""The agent loop — orchestration written by hand, not by a framework.

Each turn: build context (task + history + retrieved memories) → ask the LLM,
offering the tools → if it proposes a tool call, execute it (sandboxed,
timeout-bounded) and feed the result back → repeat until the model gives a final
answer, or a guardrail stops it:
  • max_iterations   — don't loop forever
  • circuit breaker  — if the SAME tool fails N times in a row, halt and report
                       partial progress instead of thrashing
  • token / cost budget: after every model reply, add up tokens (and dollars,
                       if prices are set); over the run's cap, stop before
                       running any more tools
  • approval gate    — in approval mode, side-effecting tools (run_code,
                       write_file) wait for a human "approve" or "reject" before
                       they run; a rejection is fed back to the model as data.
                       The human may also edit the arguments before approving
                       (checked against the tool's schema, and the model is told),
                       or "always allow" a tool for the rest of the session
                       (saved as a rule you can revoke; refused for run_code while
                       code is not isolated)
At the end the outcome is written to long-term memory for future runs to recall
(by default only runs that finished normally, so a halted or over-budget run does
not teach later runs its failure; secrets are redacted first; the user can turn it
off per run, and view, edit or forget any memory in the Memory tab),
and the whole run (status, trace, answer) is saved to the run log so it can be
inspected and replayed later.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Optional

from .config import cfg
from .db import Store
from .llm import LLM, Assistant
from .sandbox import SandboxError, get_sandbox
from .tools import TOOLS, ToolError, side_effect_tools, tool_specs, validate_args
from .usage import Budget, Prices, RunUsage


@dataclass
class Decision:
    approved: bool
    reason: str = ""
    # Replacement arguments chosen by the reviewer (None = run as proposed).
    args: Optional[dict] = None
    # Stop asking about this tool for the rest of the session.
    always: bool = False


DEFAULT_SESSION = "default"
MAX_EDITED_ARGS_CHARS = 20_000


def always_allow_blocker(tool_name: str) -> Optional[str]:
    """Why "always allow" must not be used for this tool right now, or None.

    run_code executes model-written code. Waving it through without a look is
    only reasonable when that code is contained, so it is refused while the
    sandbox is not isolated (SANDBOX=process, the default outside docker compose)."""
    if tool_name != "run_code":
        return None
    try:
        sb = get_sandbox()
    except SandboxError as e:
        return f"the code sandbox is misconfigured ({e})"
    if not sb.isolated:
        return ("run_code is not isolated (SANDBOX=process), so each call must be approved; "
                "use SANDBOX=docker or docker compose to allow it for the whole session")
    return None


# approver(run_id, call_id, tool_name, args) -> Decision. It may block (for
# example while a person clicks a button in the UI); the loop waits for it.
Approver = Callable[[str, str, str, dict], Decision]


def memory_scope() -> str:
    scope = cfg.memory_scope.strip().lower()
    return scope if scope in ("session", "all") else "session"


def should_not_remember(status: str, remember: Optional[bool]) -> Optional[str]:
    """Why this run's outcome is NOT saved as a memory, or None to save it."""
    if remember is False:
        return "you turned memory off for this run"
    if remember is True:
        return None
    mode = cfg.remember_runs.strip().lower()
    if mode == "off":
        return "REMEMBER_RUNS=off"
    if mode != "all" and status != "done":
        return (f"the run ended as {status!r}; only runs that finish normally are remembered "
                "(REMEMBER_RUNS=all to keep every outcome)")
    return None


def resolve_approval_set(spec: Optional[Iterable[str] | str]) -> set[str]:
    """Turn "run_code,write_file", ["*"], or None into a set of tool names.
    "*" means every side-effecting tool. Unknown names are ignored."""
    if spec is None:
        spec = cfg.require_approval
    names = [n.strip() for n in (spec.split(",") if isinstance(spec, str) else spec)]
    names = [n for n in names if n]
    if "*" in names:
        return set(side_effect_tools())
    return {n for n in names if n in TOOLS}

SYSTEM_PROMPT = (
    "You are a capable task-completing agent. Use the provided tools to accomplish "
    "the user's task. Think step by step, call one tool at a time, and when the task "
    "is complete, reply with a final answer and no tool call."
)


def _assistant_msg(a: Assistant) -> dict:
    return {
        "role": "assistant",
        "content": a.content,
        "tool_calls": [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
            for tc in a.tool_calls
        ] or None,
    }


class Agent:
    def __init__(self, store: Store, llm: LLM):
        self.store = store
        self.llm = llm

    def run(self, task: str, session: str | None = None, *,
            require_approval: Optional[Iterable[str] | str] = None,
            approver: Optional[Approver] = None,
            budget: Optional[Budget] = None,
            remember: Optional[bool] = None) -> Iterator[dict]:
        """Run the agent, yielding events as it works (for streaming UIs).

        require_approval: tool names that need a human decision before running
        (None = use the REQUIRE_APPROVAL setting). If a tool needs approval and
        no approver is given, the call is rejected (fail closed, never open).
        budget: per-run token / dollar caps (None = server settings).
        remember: save this run's outcome as a memory? None = REMEMBER_RUNS
        setting (only runs that finished normally, by default); False = never."""
        gated = resolve_approval_set(require_approval)
        session = session or DEFAULT_SESSION
        budget = budget if budget is not None else Budget.resolve()
        usage = RunUsage(prices=Prices.from_config())
        run_id = self.store.start_run(task, session)
        trace: list[dict] = []

        def emit(ev: dict) -> dict:
            trace.append(ev)
            return ev

        yield emit({"type": "start", "task": task, "run_id": run_id,
                    "approval_required_for": sorted(gated), "budget": budget.as_dict()})

        state = {"saved": False}
        try:
            yield from self._loop(task, session, run_id, gated, approver, emit, trace, state,
                                  budget, usage, remember)
        finally:
            if not state["saved"]:
                # The consumer stopped early (e.g. the browser tab was closed) or
                # something crashed. Record it so no run is stuck as "running".
                self.store.finish_run(run_id, status="abandoned",
                                      iterations=sum(1 for e in trace if e["type"] == "tool_call"),
                                      trace=trace, answer="", usage=usage.as_dict())

    def _loop(self, task, session, run_id, gated, approver, emit, trace, state,
              budget: Budget, usage: RunUsage, remember: Optional[bool]) -> Iterator[dict]:
        # 1) Long-term memory retrieval (this session's memories + global ones)
        memories = self.store.recall(task, top_k=cfg.memory_top_k, session=session,
                                     scope=memory_scope())
        if memories:
            yield emit({"type": "memory", "recalled": memories})

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if memories:
            mem_text = "\n".join(f"- {m['text']}" for m in memories)
            messages.append({"role": "system", "content": f"Relevant memories from past runs:\n{mem_text}"})
        messages.append({"role": "user", "content": task})

        last_failed_tool: str | None = None
        consecutive_failures = 0
        answer = ""
        status = "halted"
        tool_calls = 0

        for iteration in range(1, cfg.max_iterations + 1):
            assistant = self.llm.chat(messages, tool_specs())
            usage.add(assistant.usage)
            yield emit({"type": "usage", "iteration": iteration, **usage.as_dict(),
                        "budget": budget.as_dict()})

            if not assistant.tool_calls:
                answer = assistant.content or ""
                status = "done"
                yield emit({"type": "final", "answer": answer, "iterations": iteration})
                break

            # Budget check at the turn boundary: the reply is already paid for, but
            # if it put us over the cap we do NOT run the tools it asked for.
            over = usage.over(budget)
            if over:
                answer = f"Stopped: {over}. The tool call(s) it proposed were not run."
                status = "over_budget"
                yield emit({"type": "halted", "reason": answer, "budget_exceeded": True,
                            "usage": usage.as_dict(), "budget": budget.as_dict()})
                break

            messages.append(_assistant_msg(assistant))

            halt = False
            for tc in assistant.tool_calls:
                tool_calls += 1
                yield emit({"type": "tool_call", "name": tc.name, "args": tc.arguments,
                            "iteration": iteration, "call_id": tc.id})
                tool = TOOLS.get(tc.name)

                call_args = tc.arguments
                edited = False

                # Approval gate: ask a human before a gated tool touches anything.
                if tool is not None and tc.name in gated:
                    rule_note, auto = None, False
                    if self.store.is_always_allowed(session, tc.name):
                        # A saved rule only counts if it would still be allowed today
                        # (e.g. run_code rules stop applying if the sandbox is turned off).
                        blocker = always_allow_blocker(tc.name)
                        if blocker is None:
                            auto = True
                            decision = Decision(True)
                            yield emit({"type": "approval", "call_id": tc.id, "name": tc.name,
                                        "approved": True, "auto": True,
                                        "reason": f"always allowed in session {session!r}"})
                        else:
                            rule_note = f"saved 'always allow' rule ignored: {blocker}"
                    if not auto:
                        ev = {"type": "approval_required", "run_id": run_id, "session": session,
                              "call_id": tc.id, "name": tc.name, "args": tc.arguments,
                              "always_blocked": always_allow_blocker(tc.name)}
                        if rule_note:
                            ev["note"] = rule_note
                        yield emit(ev)
                        if approver is None:
                            decision = Decision(False, "approval required but no approver is available")
                        else:
                            try:
                                decision = approver(run_id, tc.id, tc.name, tc.arguments)
                            except Exception as e:  # noqa: BLE001 - a broken approver must fail closed
                                decision = Decision(False, f"approver error: {e}")
                        extra: dict = {}
                        # An edit is re-checked here too (the CLI and API both land here):
                        # it must fit the tool's schema, or the call is not run at all.
                        if decision.approved and decision.args is not None:
                            try:
                                if len(json.dumps(decision.args)) > MAX_EDITED_ARGS_CHARS:
                                    raise ToolError(f"larger than {MAX_EDITED_ARGS_CHARS} characters")
                                new_args = validate_args(tc.name, decision.args)
                            except (ToolError, TypeError, ValueError) as e:
                                decision = Decision(False, f"edited arguments were invalid: {e}")
                            else:
                                if new_args != tc.arguments:
                                    call_args, edited = new_args, True
                                    extra.update(edited=True, args=call_args)
                        if decision.approved and decision.always:
                            blocker = always_allow_blocker(tc.name)
                            if blocker:
                                extra["always_refused"] = blocker
                            else:
                                self.store.add_rule(session, tc.name, run_id)
                                extra["always"] = True
                        yield emit({"type": "approval", "call_id": tc.id, "name": tc.name,
                                    "approved": decision.approved, "reason": decision.reason,
                                    **extra})
                    if not decision.approved:
                        # A human "no" is guidance, not a tool failure: feed it back so the
                        # model can change course, and do NOT count it toward the breaker.
                        why = f": {decision.reason}" if decision.reason else ""
                        messages.append({"role": "tool", "tool_call_id": tc.id,
                                         "content": f"rejected by human reviewer{why}. "
                                                    "Do not retry this exact call; try another approach "
                                                    "or explain what you need."})
                        continue

                if tool is None:
                    result, ok = f"error: unknown tool {tc.name!r}", False
                else:
                    try:
                        result, ok = tool.fn(call_args), True
                    except ToolError as e:
                        result, ok = f"error: {e}", False
                    except Exception as e:  # noqa: BLE001 - never let a tool crash the loop
                        result, ok = f"error: {type(e).__name__}: {e}", False

                if edited:
                    # Tell the model, or it will reason about arguments that never ran.
                    result = (f"[note: a human reviewer edited the arguments before running; "
                              f"the call ran with {json.dumps(call_args)}]\n{result}")
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": str(result)})

                if ok:
                    yield emit({"type": "tool_result", "name": tc.name, "result": str(result)[:500]})
                    consecutive_failures, last_failed_tool = 0, None
                else:
                    yield emit({"type": "tool_error", "name": tc.name, "error": str(result)[:500]})
                    if tc.name == last_failed_tool:
                        consecutive_failures += 1
                    else:
                        last_failed_tool, consecutive_failures = tc.name, 1
                    if consecutive_failures >= cfg.circuit_breaker_threshold:
                        answer = (f"Halted: tool {tc.name!r} failed "
                                  f"{consecutive_failures} times in a row (circuit breaker).")
                        status = "halted"
                        yield emit({"type": "halted", "reason": answer})
                        halt = True
                        break
            if halt:
                break
        else:
            answer = f"Halted: reached the {cfg.max_iterations}-iteration limit."
            status = "halted"
            yield emit({"type": "halted", "reason": answer})

        # 2) Persist the outcome for future recall, unless this run should not teach
        #    later runs anything (halted, over budget, or the user said no).
        why_not = should_not_remember(status, remember)
        if why_not:
            yield emit({"type": "remembered", "saved": False, "reason": why_not})
        else:
            mem = self.store.remember(f"Task: {task}\nOutcome: {answer}", kind="task_outcome",
                                      session=session, run_id=run_id)
            yield emit({"type": "remembered", "saved": True, "memory_id": mem["id"],
                        "text": mem["text"], "redacted": mem["redacted"]})
        done = emit({"type": "done", "status": status, "run_id": run_id,
                     "usage": usage.as_dict()})
        # 3) Save the full run to the run log (history + replay).
        self.store.finish_run(run_id, status=status, iterations=tool_calls,
                              trace=trace, answer=answer, usage=usage.as_dict())
        state["saved"] = True
        yield done

    def run_sync(self, task: str, session: str | None = None, **kw) -> dict:
        """Collect the whole run into a trace + final answer (for tests/API)."""
        trace, answer, status = [], "", "halted"
        for ev in self.run(task, session, **kw):
            trace.append(ev)
            if ev["type"] == "final":
                answer = ev["answer"]
            elif ev["type"] == "halted":
                answer = ev["reason"]
            elif ev["type"] == "done":
                status = ev["status"]
        return {"trace": trace, "answer": answer, "status": status,
                "usage": trace[-1].get("usage") if trace else None,
                "run_id": trace[0]["run_id"],
                "iterations": sum(1 for e in trace if e["type"] == "tool_call")}
