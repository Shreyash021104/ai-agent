"""Reactive scripts for the MockLLM so the agent is fully demo-able without an
LLM key. `default_demo_plan` drives a small multi-tool task that also shows a
deliberate tool failure and recovery — exactly what the demo needs to prove."""
from __future__ import annotations


def mcp_notes_plan(messages: list[dict]) -> dict:
    """Keyless demo of MCP tools: uses the example notes server from
    mcp.example.json (save a note, then search for it)."""
    tool_msgs = [m.get("content") or "" for m in messages if m.get("role") == "tool"]
    n = len(tool_msgs)
    if n == 0:
        return {"tool": "notes__add_note", "args": {"text": "Loop can call tools from MCP servers"}}
    if n == 1:
        return {"tool": "notes__search_notes", "args": {"query": "mcp"}}
    if "rejected by human" in tool_msgs[0]:
        return {"content": "You declined saving the note, so I only searched the existing notes: "
                           + tool_msgs[1].split("\n", 1)[-1][:300]}
    return {"content": "I saved a note with the MCP notes server and found it again: "
                       + tool_msgs[1].replace("\n", "; ")[:300]}


def _wants_mcp_demo(messages: list[dict]) -> bool:
    from .tools import TOOLS
    task = next((m.get("content") or "" for m in messages if m.get("role") == "user"), "")
    return "note" in task.lower() and "notes__add_note" in TOOLS


def default_demo_plan(messages: list[dict]) -> dict:
    if _wants_mcp_demo(messages):
        return mcp_notes_plan(messages)
    # Drive off how many tool results we've produced so far.
    n = len([m for m in messages if m.get("role") == "tool"])
    if n == 0:
        # 1) use the sandboxed code tool
        return {"tool": "run_code", "args": {"code": "print(sum(i for i in range(1, 101)))"}}
    if n == 1:
        # 2) deliberately read a file that doesn't exist yet → induces a failure
        return {"tool": "read_file", "args": {"path": "summary.txt"}}
    if n == 2:
        # 3) recover from the failure by creating the file
        return {"tool": "write_file",
                "args": {"path": "summary.txt", "content": "The sum of 1..100 is 5050."}}
    # 4) finish, referencing recalled memory if any was injected into context.
    # If a human rejected the write in approval mode, say so honestly.
    tool_msgs = [m.get("content") or "" for m in messages if m.get("role") == "tool"]
    if any("rejected by human" in c for c in tool_msgs[2:]):
        return {"content": "I computed 1+…+100 = 5050 (via the code tool), but you "
                           "declined the write, so nothing was saved to summary.txt."}
    edit = next((c for c in tool_msgs[2:] if "edited the arguments" in c), None)
    if edit:
        ran_with = edit.split("the call ran with ", 1)[1].split("]", 1)[0]
        return {"content": "I computed 1+…+100 = 5050 (via the code tool). You edited my "
                           f"write before approving it, so it ran with {ran_with}."}
    recalled = any("Relevant memories" in (m.get("content") or "")
                   for m in messages if m.get("role") == "system")
    extra = " I also recalled context from an earlier session." if recalled else ""
    return {"content": "Done — I computed 1+…+100 = 5050 (via the code tool), "
                       "recovered from the missing-file error, and saved the result to "
                       f"summary.txt.{extra}"}


def circuit_breaker_plan(tool_name: str = "web_search") -> list[dict]:
    """Keeps calling the same tool, which the harness will make fail — used to
    prove the circuit breaker halts the agent."""
    return [{"tool": tool_name, "args": {"query": "x"}} for _ in range(6)]
