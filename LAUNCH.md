# Launch drafts (DRAFTS ONLY, not posted)

Shreyash rewrites every post in his own words before publishing. Follow any platform
rule that requires an AI-assisted label (for example X's "Made with AI" label). Parts of
this codebase, including the approval feature, were written with Claude; say so where a
community asks.

## Raw facts (verified by running the code on 2026-12-10)

- The agent loop is one file, `app/agent.py`; the whole `app/` package was 792 lines before this release.
- Runs keyless on a deterministic mock LLM; set `GROQ_API_KEY` for a real model.
- 33 automated tests, about 4 seconds locally against real Postgres.
- Approval mode: `run_code` and `write_file` pause until a human approves or rejects.
  No approver, an approver error, or a 300 s timeout all count as "rejected".
- A rejection reason is sent back to the model; rejections never trip the circuit breaker
  (breaker halts after 3 consecutive failures of the same tool).
- Every run is saved with its full trace; the History tab replays it.
- Found and fixed: model-written code could read the server's `GROQ_API_KEY` before this release.
- Since 1.1.0 (verified 2026-12-14): every run records its tokens; a run can be given a token or
  dollar budget and stops before running the tools of the reply that crossed it (status
  `over_budget`). A 1,000-token budget stopped the keyless demo after its third model call at
  1,254 estimated tokens. The mock model's counts are estimates (about 4 characters per token);
  Groq counts come from the API response. No prices are built in.
- `docker compose up --build` starts app + Postgres with no key; CI runs it on every PR.
- 48 automated tests.
- Since 1.2.0 (verified 2026-12-15): `run_code` runs in a sandbox you pick. With `SANDBOX=docker`
  every snippet gets a fresh container with no network and a read-only filesystem; it added about
  0.2 s per snippet locally (0.20 s median vs 0.013 s for a plain subprocess, 5 runs each).
  `docker compose up` puts code in a separate container on an internal network with no internet.
- `python -m app sandbox` runs a probe inside the sandbox. On the old default (plain subprocess)
  it reported honestly that code could reach the internet and write outside the workspace.
- 64 automated tests, including one that starts a real container.
- Since 1.3.0 (verified 2026-12-16): before a gated call runs you can edit its arguments as JSON.
  The edit is checked against the tool's schema and the model is told the call ran with your
  arguments. In a real run, redirecting the demo's write from `summary.txt` to `report.txt`
  made the keyless model's final answer report the edit instead of claiming `summary.txt`.
- "Always allow this tool in this session" is saved per session and revocable. It is refused
  for `run_code` while the sandbox is not isolated (HTTP 409), and a saved `run_code` rule is
  ignored if isolation is turned off later.
- 80 automated tests.
- Since 1.4.0 (verified 2026-12-16): tools from MCP servers listed in `mcp.json` show up next to
  the built-in ones. The MCP client is hand-written (`app/mcp.py`, no SDK). A server made with the
  official MCP Python SDK 2.3.0 worked unchanged in a test. On the bundled example server:
  22 ms to start and list tools, 0.11 ms median per call (200 calls).
- Every MCP tool asks first in approval mode unless the server is marked trusted and the tool
  says it is read-only. Servers get none of Loop's own secrets.
- Limitation: stdio servers only, no remote HTTP servers or OAuth yet.
- 103 automated tests.
- Since 1.5.0 (verified 2026-12-17): before this release a request with `Host: attacker.example`
  started a run that executed code (DNS rebinding), and a cross-site POST could restart MCP
  servers. Both now return 403. CI checks both against `docker compose up`.
- Optional `API_TOKEN`: sign-in form in the UI, Bearer token for scripts, HttpOnly SameSite=Strict
  cookie that holds an HMAC of the token. `python -m app api` refuses `0.0.0.0` without a token.
  The check costs about 1.5 microseconds per request (measured, 100,000 calls).
- Limitation: one shared token, no user accounts, no built-in HTTPS.
- 133 automated tests.
- Since 1.6.0 (verified 2026-12-18): before this release a run in session `bob` recalled a memory
  saved by session `alice`, and a key typed as `token=ghp_...` was saved word for word. Now recall
  is scoped to the session plus "every session" memories, and known key formats are redacted.
- Halted, rejected and over-budget runs are no longer saved as memories by default.
- Memory tab, API and CLI: search, edit, forget one or a whole session, teach a fact; a recalled
  memory can be forgotten from the run feed.
- Measured: 10,000 memories over 100 sessions, recall 786 ms unscoped vs 9.7 ms scoped (median of 5).
- Limitation: redaction is pattern based; recall still scans a session's rows in Python (no pgvector yet).
- 152 automated tests.

## Angle

You can read the entire agent loop, including the part where it asks you before it runs code.

## Show HN

**Raw facts:** see above. **Angle:** see above.

Draft:
> Show HN: Loop, a small hand-written agent loop that asks before it runs code
>
> I wanted to understand agents without a framework, so I wrote the loop myself.
> It calls tools, feeds errors back, and halts after 3 failures of the same tool.
> The newest part is approval mode: before run_code or write_file, it stops and shows
> you the arguments. If you reject, the reason goes back to the model. It runs with no
> API key on a scripted mock model. Limitation: the code sandbox is a subprocess, not a
> container, so keep it on localhost.

**Add one thing only you know:** why you built this / what broke / what you learned.

## r/LocalLLaMA

Rule (from a third-party mirror of the wiki, may be outdated): Rule 4 "Limit Self
Promotion": "The 1/10th rule is a good guideline: self-promotion should not be more than
10% of your content." Also: "Affiliation must be disclosed." Rule 3 says
"Completely/primarily LLM generated copy, code is not allowed." Check the live rules before
posting; because parts of this repo were AI-assisted, read Rule 3 carefully and disclose.

Draft:
> I built a small agent loop that works with Groq's llama-3.3-70b and asks before it acts.
> Before run_code or write_file it pauses and shows the arguments. Reject with a reason and
> the model gets the reason. No key needed to try it, there's a scripted mock mode.
> Sandbox is just a subprocess for now. Disclosure: it's my project.

**Add one thing only you know:** why you built this / what broke / what you learned.

## r/Python

Rule: could not be verified this meeting (the rules page was not reachable). A secondary
article says r/Python sends solo project showcases to a weekly thread. Check the sidebar
and post in the showcase thread if that is the rule.

Draft:
> Wrote a tool-calling agent in plain Python with FastAPI and psycopg, no agent framework.
> The tool gate is a threading.Event per pending call, so a streamed run can wait for a
> second HTTP request to approve it. Times out to "reject" after 300 s. It only works in
> one process so far.

**Add one thing only you know:** why you built this / what broke / what you learned.

## X (under 280 characters)

> My agent now asks before it runs code. run_code and write_file pause, show args,
> wait for approve/reject. Rejection reason goes back to the model. Runs keyless on a
> mock LLM. Sandbox is still just a subprocess. github.com/Shreyash021104/ai-agent

**Add one thing only you know:** why you built this / what broke / what you learned.

## LinkedIn

> I added approval mode to my agent project. Before it runs code or writes a file, it
> stops and shows me exactly what it wants to do. While building it I found the code tool
> could read my API key from the environment, which I fixed first. Next is a Docker setup.
> #python

**Add one thing only you know:** why you built this / what broke / what you learned.

## Avoid

- r/opensource: a secondary source reports it now removes announcements of solo and
  substantially LLM-generated projects (October 2026). Not verified on Reddit itself.

## Awesome lists to consider (sections not verified; check each list's CONTRIBUTING first)

- e2b-dev/awesome-ai-agents (open-source agents section)
- kyrolabs/awesome-agents (frameworks / tools section)
