# Loop — AI Agent with Tool-Calling & Memory

A task-completing AI agent with a **hand-written agent loop** (no LangChain): it calls real
tools — sandboxed code execution, scoped file I/O, web search — maintains **long-term memory**
across sessions, and **recovers from tool failures** with a circuit breaker and iteration
limits. Runs **keyless** on a deterministic mock LLM, or on Groq with a free API key.

<p align="center">
  <img src="docs/demo.gif" alt="The agent planning a task, calling tools one at a time, recovering from a failed tool call, and recalling a memory from a previous run" width="100%" />
  <br>
  <em>The agent working a task tool-by-tool, recovering from a deliberate tool failure, then recalling a memory from an earlier run. (<a href="docs/demo.mp4">full-quality video</a>)</em>
</p>

## Quick start (one command, no API key)

```bash
git clone https://github.com/Shreyash021104/ai-agent && cd ai-agent
docker compose up --build        # app + Postgres + code sandbox; open http://127.0.0.1:8095
```

It starts on the keyless mock model. For a real model, put `GROQ_API_KEY=gsk_...` in a
`.env` file next to `docker-compose.yml` (free key at [console.groq.com](https://console.groq.com))
and run the same command. CI runs this exact quick start on every pull request.
No Docker? See [Running locally](#running-locally).

## New: see, fix and forget what the agent remembers

Every finished run is saved as a memory, and later runs recall the few most similar
memories into their prompt. That is useful until a memory is wrong, private or stale:
then it quietly steers every later run. The new **Memory** tab (and API and CLI) puts
you in charge of it.

<p align="center">
  <img src="docs/memory.png" alt="The Memory tab: a form to teach the agent a fact or preference, a search box with session and kind filters, and memory cards with kind, session, a '1 redacted' badge, and run, edit and forget buttons" width="100%" />
  <br>
  <em>Real screenshot: memories from two sessions plus one for every session. The token typed into a fact was redacted before saving.</em>
</p>

- **See** every memory, newest first, or **search** by meaning or exact words. Filter by
  session and kind (fact, preference, task outcome). Each saved outcome links to its run.
- **Fix** a memory in place (it is re-embedded, so recall uses the new wording), or
  **teach** the agent a fact or preference for one session or for every session.
- **Forget** one memory, or a whole session. During a run, each recalled memory has a
  `forget` button, and the "saved to memory" card has `undo`.
- **Turn it off per run** with the "Remember this run" box (`--no-remember` in the CLI,
  `"remember": false` in the API).

<p align="center">
  <img src="docs/memory-run.png" alt="A run feed: 'recalled 3 memories' with a forget button on each, the final answer, and a 'saved to memory' card with an undo button" width="100%" />
</p>

Three defaults changed, because we tested what happened before:

| Before 1.6.0 (checked on a live server) | Now |
|---|---|
| A run in session `bob` recalled a memory saved by session `alice`. | A run recalls only its own session's memories plus ones you saved for every session (`MEMORY_SCOPE=all` restores the old way). |
| A rejected, halted or over-budget run was saved, so later runs learned "Stopped: over budget". | Only runs that finish normally are saved (`REMEMBER_RUNS=all` keeps everything, `off` saves nothing). |
| A key typed into a task (`token=ghp_...`) was saved word for word and pasted into later prompts. | Known key formats (Groq, OpenAI, GitHub, AWS, Slack, Google, private keys), `password=`/`token=`/`Bearer` values and passwords in URLs become `[redacted]` before saving. |

Measured on this machine: with 10,000 memories spread over 100 sessions, recall took
786 ms per run across all sessions and 9.7 ms scoped to one session (median of 5).
Redaction adds about 20 microseconds per memory.

```bash
python -m app memory                       # newest memories
python -m app memory search "deploy"       # ranked by similarity
python -m app memory add --kind preference "Reports go in reports/"   # every session
python -m app memory forget <id>           # or: forget --session work
curl -X DELETE "http://127.0.0.1:8095/api/memories?session=work"   # API: forget a session
```

API: `GET /api/memories?q=&session=&global=&kind=`, `POST /api/memories`,
`PATCH /api/memories/{id}`, `DELETE /api/memories/{id}`, `DELETE /api/memories?session=..`
(a filter or `all=true` is required, so a missing parameter never wipes everything),
`GET /api/memories/stats`, and `GET /api/memories/preview?task=..&session=..` to see what a
task would recall before running it.

Honest limits: redaction is pattern based, so a secret in an unusual format can still be
saved (forget it in the Memory tab); recall still scans the session's rows in Python, so
very large single sessions will want pgvector (on the roadmap).

## New: approve tool calls from your phone (safely)

Loop can run code and write files, so the API now checks who is asking. Set an
access token and you can run Loop on a home server or a cloud VM and approve its
tool calls from any browser; leave it unset and Loop stays a localhost-only tool,
now protected against the browser attacks that hit local AI servers.

```bash
export API_TOKEN=$(python -m app token)      # 43 random characters
API_HOST=0.0.0.0 python -m app api           # open http://your-server:8095 and paste the token
curl -H "Authorization: Bearer $API_TOKEN" http://your-server:8095/api/runs
```

With Docker: `API_TOKEN=... API_PUBLISH=0.0.0.0 docker compose up --build`.

<p align="center">
  <img src="docs/login.png" alt="The Loop sign-in form: a token field, a 'wrong token' error and a Sign in button" width="70%" />
  <br>
  <em>Real screenshot: with API_TOKEN set, the UI asks for the token first (here after a wrong one).</em>
</p>

| Without `API_TOKEN` (default) | With `API_TOKEN` |
|---|---|
| Answers only requests addressed to `localhost`, `127.0.0.1` or `[::1]` (plus `ALLOWED_HOSTS`). This blocks **DNS rebinding**, where a web page points its own domain at 127.0.0.1 to talk to local servers. | Every API request needs `Authorization: Bearer <token>` or the sign-in cookie. Any host name works, or only those in `ALLOWED_HOSTS` if you set it. |
| `python -m app api` refuses to listen on `0.0.0.0` (override with `ALLOW_NO_AUTH=1` only behind your own proxy or firewall). | The cookie is HttpOnly and SameSite=Strict, holds an HMAC of the token (not the token), and dies when you change the token. 10 failed logins per minute per address lock that address out for the rest of the minute. |

Always on: POST/DELETE requests from another site's page are refused (Origin check,
`ALLOWED_ORIGINS` for extra front ends), and the UI cannot be framed by another site
(so nobody can trick you into clicking Approve). `GET /healthz` needs no login.

Before this release, we checked: a request with `Host: attacker.example` could start a
run that executed code, and a cross-site form POST could restart MCP servers. Both now
get 403, and CI checks both against `docker compose up` on every pull request. The MCP
spec asks local servers to do the same ("Servers MUST validate the Origin header ... to
prevent DNS rebinding attacks"), and a similar default was the subject of CVE-2025-66414
in the MCP TypeScript SDK.

Honest limits: one shared token, no user accounts or roles; no HTTPS of its own (put
Caddy or nginx in front when you go beyond your LAN, or the token travels in clear text).

## New: plug in tools from any MCP server

Loop now speaks [MCP](https://modelcontextprotocol.io) (Model Context Protocol), the common
format for sharing agent tools. List a server in `mcp.json` and its tools appear next to the
built-in ones: the model can call them, and approvals, budgets, the circuit breaker and the
run history treat them like any other tool. The client is hand-written (about 400 lines in
`app/mcp.py`, no SDK), like the rest of the loop.

```bash
cp mcp.example.json mcp.json      # a tiny keyless example server (examples/mcp_notes_server.py)
python -m app tools               # lists every tool and each server's status
python -m app api                 # Tools tab; try the "MCP: save & find a note" example
```

<p align="center">
  <img src="docs/mcp-tools.png" alt="The Tools tab: the notes MCP server is connected and trusted, with 3 tools; notes__add_note asks first, notes__search_notes and notes__word_count run freely" width="80%" />
  <br>
  <em>Real screenshot (keyless mock mode): built-in tools and the example MCP server's tools, and which ones ask first.</em>
</p>

<p align="center">
  <img src="docs/mcp-run.png" alt="A run that calls notes__add_note after approval, then notes__search_notes without asking, and gives a final answer" width="80%" />
  <br>
  <em>The same server in a run: the write waited for approval, the trusted read-only search did not.</em>
</p>

`mcp.json` uses the same shape as Claude Desktop and Cursor, so existing entries can be pasted in:

```json
{"mcpServers": {
  "notes": {"command": "python", "args": ["examples/mcp_notes_server.py"],
            "env": {"NOTES_DIR": "workspace"}, "trusted": true, "timeout": 20},
  "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
             "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"}}
}}
```

| Key | Meaning |
|---|---|
| `command`, `args` | the program to start; Loop talks to it over stdin/stdout |
| `env` | the **only** environment the server gets besides PATH, HOME and locale. `${NAME}` copies one variable from Loop's environment. Loop's own secrets (`GROQ_API_KEY`, `DATABASE_URL`, `SANDBOX_TOKEN`) are never passed on |
| `trusted` | default `false`. Only a trusted server's `readOnlyHint: true` lets a tool skip approval |
| `timeout` | seconds per call (default `TOOL_TIMEOUT_SECONDS`) |

Safety rules, following the MCP spec, which says clients must treat tool annotations as
untrusted unless the server is trusted, and should keep a human able to deny tool calls:

- **Every MCP tool asks first** in approval mode, unless its server is `"trusted": true` *and*
  the tool declares `readOnlyHint: true`. An untrusted server claiming "read-only" still asks.
- Tools are named `<server>__<tool>`, so a server cannot shadow `run_code` or `write_file`
  (a clash is skipped and shown in the Tools tab).
- Each call has a timeout. A server that times out or crashes is stopped and started again
  on the next call, and its last stderr lines are shown in the Tools tab.
- Results are flattened to text and capped at 4,000 characters; images are described, not sent.

| Endpoint | What it does |
|---|---|
| `GET /api/tools` | every tool: source (`builtin` or `mcp:<server>`), schema, whether it asks first |
| `GET /api/mcp` | config path and each server's status, tools and recent stderr |
| `POST /api/mcp/reload` | re-read `mcp.json` and restart servers (409 while a call waits for approval) |

Honest limits: only local **stdio** servers for now (no remote HTTP servers, no OAuth).
Text, image and resource results are supported; MCP prompts, resources browsing and
sampling are not. With `docker compose up`, servers run inside the app container, so they
must be installed in that image (the example server is not copied into it yet). Measured on
the example server: 22 ms to start and list tools, 0.11 ms median per call (200 calls).
Tested against a server built with the official MCP Python SDK 2.3.0 in CI.

## How Loop compares

| | Loop | OpenAI Agents SDK | LangChain | pydantic-ai | smolagents |
|---|---|---|---|---|---|
| Loop you can read in one file | yes (`app/agent.py`) | no | no | no | no |
| Approve before a tool runs | yes, live in a UI, CLI and API | yes, pause and resume [1] | yes, middleware [2] | not verified | not verified |
| Edit arguments before approving | yes | not documented [1] | yes [2] | not verified | not verified |
| Per-run token and dollar budget | yes, live meter | not verified | not verified | yes, `UsageLimits` [3] | not verified |
| Code sandbox without a paid service | Docker or compose | n/a | n/a | n/a | Docker and others [4] |
| MCP tools | stdio, approval-gated by default | yes [5] | yes, adapters [6] | yes [7] | yes [8] |
| Runs with no API key | yes (mock model) | not verified | not verified | not verified | not verified |

"Not verified" means we did not confirm it in their docs, not that it is missing.
Sources: [1] [OpenAI Agents SDK, human in the loop](https://openai.github.io/openai-agents-python/human_in_the_loop),
[2] [LangChain, human in the loop](https://docs.langchain.com/oss/python/langchain/human-in-the-loop),
[3] [pydantic-ai usage limits](https://pydantic.dev/docs/ai/api/pydantic-ai/usage/),
[4] [smolagents, secure code execution](https://huggingface.co/docs/smolagents/main/tutorials/secure_code_execution.md),
[5] [OpenAI Agents SDK, MCP](https://openai.github.io/openai-agents-python/mcp),
[6] [LangChain, MCP](https://docs.langchain.com/oss/python/langchain/mcp/index.html),
[7] [pydantic-ai, MCP client](https://ai.pydantic.dev/mcp/client),
[8] [smolagents, tools](https://huggingface.co/docs/smolagents/en/reference/tools).

## Model-written code runs in a real sandbox

`run_code` runs Python the model wrote, and the model can be steered by anything it read
(a web page, a file). So that code should not be able to reach the internet, read your
secrets or write outside the workspace. Loop now runs it in a sandbox you choose, and
can **prove** what the code can and cannot do by running a probe inside it.

<p align="center">
  <img src="docs/sandbox.png" alt="The Sandbox tab: SANDBOX=docker, and a check where all five probes pass: no internet, no secrets, cannot write outside the workspace, not root, workspace usable" width="80%" />
  <br>
  <em>Real screenshot: the Sandbox check with <code>SANDBOX=docker</code>, run locally with a minimal Python image.</em>
</p>

| `SANDBOX=` | Where code runs | Isolated? |
|---|---|---|
| `process` (default for `python -m app`) | a child process on your machine: no secrets in its env, CPU limit, timeout | **No**: it can use the network and write outside the workspace. The UI shows a warning badge. |
| `docker` | a fresh container per snippet: `--network none`, read-only filesystem, all capabilities dropped, no new privileges, 256 MB memory, 64 processes, only the workspace mounted, never root | Yes. Needs Docker. About 0.2 s extra per snippet (measured: 0.20 s median vs 0.013 s for `process`). |
| `remote` (what `docker compose up` uses) | a separate `sandbox` container on an internal network with no route to the internet, read-only, no capabilities, no secrets | Yes. The agent API also refuses requests that come from the sandbox, so code cannot approve its own tool calls. |

```bash
python -m app sandbox                    # PASS / FAIL for each check, exit code 1 if not isolated
SANDBOX=docker python -m app api         # local run, every snippet in its own container
curl -X POST localhost:8095/api/sandbox/check
```

CI runs the check against `docker compose up` on every pull request and fails if the
sandbox can reach the internet, sees a secret, can write outside the workspace, or can call
the agent's API.

## See what every run costs, and cap it

An agent that loops can quietly burn tokens. Loop now counts the tokens of every model
reply, shows a live meter while the run works, and can stop a run that goes over a
**token budget** or a **dollar budget**. When a run goes over, it stops *before* running
the tools the model just asked for, so a budget stop never leaves a half-done write behind.

<p align="center">
  <img src="docs/budget.png" alt="A run with a 1,000-token budget: the live meter shows 1,254 tokens and the run is stopped by budget before its next tool call" width="80%" />
  <br>
  <em>Real screenshot (keyless mock mode, example prices of $0.59 / $0.79 per million tokens set by hand):
  a 1,000-token budget stops the run after its third model call.</em>
</p>

The **Usage** tab adds it all up: runs, tokens, average per run, cost, runs stopped by a
budget, tokens per day and the five most expensive runs (click one to replay it).

<p align="center">
  <img src="docs/usage.png" alt="The Usage tab: runs, tokens, average per run, cost, runs stopped by budget, and the most expensive runs" width="80%" />
</p>

```bash
python -m app run --max-tokens 20000 --max-cost 0.05 "your task"   # cap one run
python -m app usage 7                                              # last 7 days
python -m app history                                              # now with tokens and cost
```

| Setting / field | Meaning |
|---|---|
| `MAX_TOKENS_PER_RUN`, `MAX_COST_PER_RUN_USD` | default caps for every run (empty or 0 = no cap) |
| `PRICE_INPUT_PER_MTOK`, `PRICE_OUTPUT_PER_MTOK` | US dollars per million tokens, copied from your provider's pricing page |
| `POST /run` with `"max_tokens"` / `"max_cost_usd"` | caps for this run only (0 turns a cap off) |
| `GET /api/usage?days=30` | totals, per day, and the top 5 runs |

Honest limits:
- **Token counts are real with Groq** (read from the `usage` block of each response) and
  **estimates with the keyless mock** (about 4 characters per token). Estimates are always
  labelled "estimated" in the UI, CLI and API.
- **No prices are built in**, because they change. Without prices, cost shows as
  "unknown", never a guessed number, and a dollar cap cannot be enforced (the token cap still works).
- The check runs after each model reply, so a run can overshoot by one reply. That reply is
  already paid for; its tool calls are not run. A final answer that crosses the line is kept.

## Ask before it acts (approval mode) and see every past run

An agent that can run code and write files should not do it behind your back.
Tick **"Ask me before side-effecting tools run"** in the UI (on by default) and the
agent stops before every `run_code` or `write_file` call, shows you the exact
arguments, and waits. You then have four choices:

- **Approve** and it runs as proposed.
- **Edit, then approve.** The arguments are an editable JSON box. Fix the file name,
  trim the code, then click **Approve edited call**. The edit is checked against the
  tool's schema (no unknown keys, required keys present, right types), and the
  model is told the call ran with your arguments, so it does not reason about
  something that never happened.
- **Always allow this tool in this session.** Tick the box and that tool stops
  asking for every later run in the same session (the **Session** box, `default`
  unless you change it). Rules show up as chips next to the Session box; click ✕
  to revoke. Auto-approved calls are still written to the trace.
- **Reject** (optionally with a reason). The call never executes; the reason goes
  back to the model so it can change course.

Every run, including who approved what, is saved and shown in the **History** tab,
where you can replay its full trace.

<p align="center">
  <img src="docs/approval.png" alt="The agent paused before a write_file call; the arguments were edited in a JSON box and 'Always allow write_file in session demo' is ticked" width="80%" />
  <br>
  <em>Real screenshot (keyless mock mode): the write was redirected to report.txt and write_file is about to be always allowed in this session.</em>
</p>

<p align="center">
  <img src="docs/always-allow.png" alt="After approving: 'approved with edits', the tool result notes the edit, and a write_file rule chip appears next to Session" width="80%" />
  <br>
  <em>The same run afterwards: the trace shows what actually ran, and the rule chip can be revoked with one click.</em>
</p>

**"Always allow" is refused for `run_code` while code is not isolated.** With the
default `SANDBOX=process`, model-written code can reach your network and disk, so
waving it through unseen is not offered (the checkbox is disabled and the API
answers 409). Under `docker compose up` or `SANDBOX=docker` it works. A rule saved
while isolated is ignored, and you are asked again, if you later run without isolation.

The same works in the terminal and over HTTP:

```bash
python -m app run --approve "Compute the sum of 1..100 and save it to a file"
#   y = approve, e = edit the arguments (JSON), a = always allow in this session, n = reject
python -m app run --approve --session work "..."   # rules are per session
python -m app rules            # list "always allow" rules
python -m app rules revoke work write_file
python -m app history          # last 10 runs: status, tool count, id, task
python -m app show RUN_ID      # one run's full saved trace as JSON
```

| Endpoint | What it does |
|---|---|
| `POST /run` with `"require_approval": ["*"]` | stream a run; gated calls emit `approval_required` and wait |
| `POST /api/runs/{run_id}/approvals/{call_id}` | `{"approved": false, "reason": "..."}` decides a waiting call; add `"args": {...}` to approve edited arguments (400 if they do not fit the tool) and `"always": true` to always allow that tool in the run's session (409 for `run_code` when not isolated) |
| `GET /api/approval-rules?session=work` | the session's "always allow" rules |
| `DELETE /api/approval-rules?session=work&tool=write_file` | revoke a rule |
| `GET /api/approvals` | calls currently waiting for a decision |
| `GET /api/runs`, `GET /api/runs/{run_id}` | run history and one run's full trace |

Safety rules: approval **fails closed**. No approver, an approver error, or no
decision within `APPROVAL_TIMEOUT_SECONDS` (default 300) all count as "rejected".
A rejection is guidance, not a failure, so it never trips the circuit breaker.
Set `REQUIRE_APPROVAL=*` to turn approval on for every API and CLI run by default.

## The problem this is built around

The gap between "I've called an LLM API" and "I understand agents" is the gap that gets you
past the résumé screen for AI roles. This project closes it by building the agent loop *by
hand*, so the interesting, production-shaping problems are visible instead of hidden inside a
framework:

1. **The agent loop itself.** The model doesn't "do" anything — it proposes a **tool call**;
   *you* execute it and feed the result back; repeat until it produces a final answer. That
   propose → execute → observe cycle is the entire ballgame, and it's ~40 lines here.
2. **Tool-calling protocol.** Tools are described to the model as JSON-schema functions; the
   model returns a structured call; you dispatch it. Getting the message format right
   (assistant tool-call messages, `tool` result messages) is what makes multi-turn tool use
   actually work.
3. **Failure handling — the part that separates a toy from a real agent.** What happens when a
   tool errors, or the model loops calling the same failing tool forever? Here: the error is
   fed back so the model can adapt, a **circuit breaker** halts the agent if one tool fails N
   times in a row, and a hard **iteration cap** bounds every run. It reports partial progress
   instead of thrashing or burning tokens.
4. **Memory.** Short-term memory is the running message history; **long-term memory** is a
   vector store — each run's outcome is embedded and saved, and future runs retrieve the most
   relevant past memories into their context.

## Runs with zero setup: keyless mock mode

With no `GROQ_API_KEY`, the agent runs on a **deterministic mock LLM** that drives a small
multi-tool task (compute with the code tool → hit a missing-file error → recover → save the
result). This makes the whole system — loop, tools, guardrails, memory — testable in CI and
demo-able on any machine with **no API key and no network**. Set a free Groq key and the exact
same loop runs a real tool-calling model.

## Architecture

```
  User task ─► Agent loop
                 │  1. build context: task + running history + retrieved memories
                 │◄──────────────────────────────────── long-term memory (Postgres, cosine top-k)
                 ▼
             2. LLM.chat(messages, tools)   ── mock or Groq, same interface
                 │
          proposes a tool call? ──► 3. execute tool (sandboxed, timeout-bounded)
                 │                         success → feed result back, loop
                 │                         failure → feed error back
                 │                                    same tool fails N× → circuit breaker halts
                 │  add the reply's tokens to the run total ─► over budget? stop here
                 ▼
            final answer (or halted: iteration cap / breaker / budget)
                 │
                 └─► 4. store the outcome in long-term memory for next time
```

## The tools

| Tool | What it does | Safety |
|---|---|---|
| `run_code` | Executes a Python snippet, returns stdout/stderr | Runs in the configured **sandbox** (`process`, `docker` or `remote`), wall-clock **timeout**, **no server secrets in its environment**, approval-gated |
| `write_file` / `read_file` | Read/write text in the agent's workspace | Paths resolved and **confined to the workspace** (traversal blocked); `write_file` is approval-gated |
| `web_search` | Looks up info via DuckDuckGo (no key) | Timeout-bounded; graceful failure |

## The hardest decisions

### 1. Write the loop, don't import it
The loop is `app/agent.py` — build context, call the model with tool specs, dispatch any tool
call, append the result, repeat. Doing it by hand means the failure paths are *mine* to design
(below) rather than a framework's to hide. When a framework breaks in production, this is the
understanding that lets you fix it.

### 2. The circuit breaker (the "senior" bit)
An agent that calls a failing tool, sees the error, and calls it again — forever — is the most
common way agents burn money. The breaker tracks **consecutive failures of the same tool**;
at the threshold (default 3) it halts and returns partial progress. Combined with the
iteration cap, no run can loop or thrash without bound. `test_agent.py` proves it stops at 3,
not at the 6 calls the script requested.

### 3. Tool failures are data, not exceptions
A tool raising `ToolError` isn't a crash — the error string is fed back to the model as the
tool result, so the model can *adapt* (try a different path, a different tool). The demo shows
this: the agent reads a file that doesn't exist, gets the error, and recovers by writing it.

### 4. Memory as retrieval, not a giant prompt
You can't stuff every past interaction into the context window. So outcomes are **embedded and
stored**, and each new task retrieves only the top-k most similar memories (cosine) above a
relevance floor. The embedder is dependency-free and deterministic by default (hashed
character n-grams); swapping in a neural embedder (fastembed/OpenAI) or pgvector's `<=>` +
HNSW index is a localized change — the architecture is the point.

## Verifying it yourself

Tests run on the **mock LLM** (deterministic) against a real Postgres — no key, no network:

```bash
python scripts/migrate.py
python -m pytest -q
```

They cover: the agent **completing a multi-tool task and recovering** from a deliberate tool
failure; the **circuit breaker** halting repeated same-tool failures at the threshold; an
unknown tool being handled as an error (not a crash); **sandboxed code execution** with a
timeout; **path-traversal** being blocked in the file tools; and memory **store → similarity
retrieval** (relevant memory found, irrelevant query returns nothing); the **approval gate**
(approved calls run, rejected calls never execute, missing/broken/slow approvers fail
closed, rejections don't trip the breaker); the **run log** (every run saved, abandoned
streams recorded); and an **end-to-end HTTP run** on a live server that pauses for
approval and resumes when a second request decides it; and **cost control** (token
counting for mock and Groq replies, dollar maths, token and dollar budgets that stop
the run before its next tool call, a budget beating a pending approval, the usage
summary, and upgrading a database created by version 1.0); and the **code sandbox**
(the Docker command is locked down, the sandbox service runs code, enforces its token and
timeouts, the self check reports gaps honestly, the API refuses calls from the sandbox, and,
when `LOOP_TEST_DOCKER_IMAGE` is set, a real container with no network and a read-only
filesystem whose runaway snippet is killed); and **memory you control** (only finished runs
are saved, per-run opt out, recall scoped to the session, secrets redacted, and the memory
API and CLI: add, search, edit, delete, and bulk forget that refuses to run without a filter).

## Running locally

Requires Python 3.11+ and PostgreSQL.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/migrate.py
python -m app api                       # chat UI at http://localhost:8095
python -m app token                     # a random API_TOKEN, to serve beyond localhost
# or run once in the terminal:
python -m app run "Compute the sum of 1..100 and save it to a file"
```

For a real model, set a free key from [console.groq.com](https://console.groq.com):
```bash
export GROQ_API_KEY=gsk_...
```

## What I'd change at 10× scale

- **A neural embedder + pgvector** (`<=>` operator, HNSW index) for semantic memory at scale;
  the embedder is already abstracted behind one function.
- **A stronger sandbox boundary**: containers share the host kernel. For untrusted
  multi-tenant use, run the sandbox under gVisor (`--runtime=runsc`) or a microVM.
- **Approvals across several API workers.** Pending approvals live in one process
  (a dict plus `threading.Event`); with several workers they would move to Postgres
  `LISTEN/NOTIFY` or Redis so any worker can accept the decision.
- **Parallel tool calls** — the loop currently executes tool calls sequentially; models can
  request several at once.
- **Streaming tokens** from the model (not just events) for a snappier UI.
- **Memory hygiene**: you can now see, edit and forget memories, and failed runs are no
  longer saved; next would be dedupe/summarize and recency/importance weighting so a
  long-lived session does not drown relevant facts.

## Security

See [SECURITY.md](SECURITY.md). Short version: use `docker compose up` or `SANDBOX=docker`
before giving the agent untrusted tasks (run `python -m app sandbox` to check), keep the
API on localhost unless you set `API_TOKEN` (and use HTTPS beyond your LAN), and use
approval mode with a real model.

## License

MIT
