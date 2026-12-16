"""A tiny MCP server (standard library only) so you can try MCP tools in Loop
with no install and no API key:

    cp mcp.example.json mcp.json && python -m app api      # then open the Tools tab

It speaks MCP over stdio (one JSON-RPC message per line) and offers three tools:
  add_note      save a short note           (changes things: asks first)
  search_notes  find notes containing text  (readOnlyHint: true)
  word_count    count words in a text       (readOnlyHint: true)

Notes are kept in $NOTES_DIR/notes.json (default: the current directory).
It is also the server the test suite talks to."""
from __future__ import annotations

import json
import os
import sys

NOTES = os.path.join(os.environ.get("NOTES_DIR", "."), "notes.json")

TOOLS = [
    {"name": "add_note", "title": "Add note",
     "description": "Save a short note so it can be found later.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                     "required": ["text"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "search_notes", "title": "Search notes",
     "description": "Return saved notes that contain the query (case-insensitive).",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                     "required": ["query"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "word_count", "title": "Word count",
     "description": "Count the words in a piece of text.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                     "required": ["text"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
]


def _load() -> list[str]:
    try:
        with open(NOTES, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def call(name: str, args: dict) -> dict:
    def text(t: str, error: bool = False) -> dict:
        return {"content": [{"type": "text", "text": t}], "isError": error}

    if name == "add_note":
        note = str(args.get("text", "")).strip()
        if not note:
            return text("text must not be empty", error=True)
        notes = _load() + [note]
        os.makedirs(os.path.dirname(os.path.abspath(NOTES)), exist_ok=True)
        with open(NOTES, "w", encoding="utf-8") as f:
            json.dump(notes, f)
        return text(f"saved note #{len(notes)}")
    if name == "search_notes":
        q = str(args.get("query", "")).lower()
        hits = [f"#{i}: {n}" for i, n in enumerate(_load(), 1) if q in n.lower()]
        return text("\n".join(hits) if hits else f"no notes contain {q!r}")
    if name == "word_count":
        return text(str(len(str(args.get("text", "")).split())))
    raise KeyError(name)


def handle(msg: dict):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:          # a notification: nothing to answer
        return None
    if method == "initialize":
        result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "loop-notes-example", "version": "1.0.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        p = msg.get("params", {})
        try:
            result = call(p.get("name"), p.get("arguments") or {})
        except KeyError:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"Unknown tool: {p.get('name')}"}}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
