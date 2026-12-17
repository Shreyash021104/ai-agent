# Changelog

All notable changes to this project are written down here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.6.0] (not tagged yet)

### Added
- Memory tab: list, search (meaning or exact words), filter by session and kind,
  edit, forget, forget a whole session, and teach the agent a fact or preference
  for one session or every session. Each saved run outcome links to its run.
- During a run, every recalled memory has a "forget" button and the new
  "saved to memory" card has "undo". A "Remember this run" box turns saving off
  for one run (`--no-remember` in the CLI, `"remember": false` in the API).
- API: `GET/POST /api/memories`, `GET/PATCH/DELETE /api/memories/{id}`,
  `DELETE /api/memories?session=..&kind=..` (needs a filter or `all=true`),
  `GET /api/memories/stats`, `GET /api/memories/preview`.
- CLI: `python -m app memory [SESSION]`, `memory search`, `memory add`,
  `memory forget ID|--session S`. `python -m app run` prints what it recalled and
  saved.
- `MEMORY_SCOPE` and `REMEMBER_RUNS` settings.

### Changed
- A run now recalls only its own session's memories plus memories saved for
  every session (`MEMORY_SCOPE=all` restores the old behaviour). With 10,000
  memories over 100 sessions this cut recall from 786 ms to 9.7 ms.
- Only runs that finish normally are saved as memories (`REMEMBER_RUNS=all` for
  the old behaviour, `off` for none). The run trace says why a run was not saved.
- `GET /api/memories` now returns `session`, `run_id`, `updated_at` and
  `redacted` and accepts filters; with `q` it also matches exact words.

### Security
- Secrets are redacted before a memory is saved or edited (common API key
  formats, `password=`/`token=`/`Bearer` values, private keys, passwords in URLs),
  so a key typed into a task is no longer pasted into later prompts.
- Memories from one session no longer leak into another session's prompt.

## [1.5.0] (not tagged yet)

### Added
- Optional access token: `API_TOKEN` turns on a login. The UI shows a sign-in
  form, the API accepts `Authorization: Bearer <token>`, and `POST /api/login` /
  `POST /api/logout` / `GET /api/auth` manage an HttpOnly session cookie.
  `python -m app token` prints a random token. `GET /healthz` for probes.
- `API_PUBLISH` in docker compose to publish beyond 127.0.0.1 (with a token).
- Workflow that builds and publishes the container image to GitHub Container
  Registry when a `v*` tag is pushed.

### Security
- Fixed: the API answered requests with any Host header, so a web page using
  DNS rebinding could start runs that execute code. Without a token it now
  answers only requests addressed to loopback names or `ALLOWED_HOSTS`.
- Fixed: cross-site POSTs without a body (for example `/api/mcp/reload`) were
  accepted. State-changing requests now need a matching Origin.
- `python -m app api` refuses to listen on a non-loopback address without a
  token (`ALLOW_NO_AUTH=1` to override behind your own proxy).
- Anti-framing and nosniff headers on every response.

## [1.4.0] (not tagged yet)

### Added
- MCP tools: list stdio MCP servers in `mcp.json` (or `MCP_CONFIG`) and their
  tools become agent tools named `<server>__<tool>`. Hand-written JSON-RPC
  client in `app/mcp.py` (initialize, paginated tools/list, tools/call,
  timeouts with cancel, restart after a crash or timeout).
- Tools tab in the UI, `GET /api/tools`, `GET /api/mcp`, `POST /api/mcp/reload`
  and `python -m app tools`.
- `examples/mcp_notes_server.py` (standard library only) and
  `mcp.example.json`; the keyless demo model uses it for "save a note" tasks.
- README: MCP section with two real screenshots, and a comparison table with sources.
- CI installs the official MCP Python SDK so the interop test runs.

### Security
- Every MCP tool asks first in approval mode unless its server is marked
  trusted and the tool declares `readOnlyHint: true`.
- MCP servers do not inherit the app's environment; only PATH, HOME, locale
  and the variables listed for them are passed. `mcp.json` is git-ignored.

## [1.3.0] (not tagged yet)

### Added
- Edit a tool call's arguments before approving it (UI JSON editor, `e` in the
  CLI, `"args"` in the approval API). Edits are validated against the tool's
  schema; the model is told the call ran with edited arguments.
- "Always allow this tool in this session": a per-session rule saved in
  Postgres, shown as revocable chips in the UI, `GET`/`DELETE
  /api/approval-rules`, `python -m app rules [revoke SESSION TOOL]`, and
  `--session` / `a` in `python -m app run --approve`. Auto-approvals are
  recorded in the trace.
- Session box in the UI (remembered in the browser).
- CODE_OF_CONDUCT.md.

### Security
- "Always allow" is refused (409) for `run_code` unless the code sandbox is
  isolated; saved `run_code` rules are ignored once isolation is off.

## [1.2.0] (not tagged yet)

### Added
- Code sandbox for `run_code`, chosen with `SANDBOX`: `process` (previous
  behaviour), `docker` (fresh locked-down container per snippet: no network,
  read-only filesystem, no capabilities, resource limits, non-root) and
  `remote` (a separate sandbox service, `python -m app.sandbox_server`).
- `docker compose up` now runs code in a `sandbox` container on an internal
  network with no internet access, and the API refuses requests coming from it.
- Sandbox self check: a probe runs inside the sandbox and reports internet
  access, secrets, writable paths outside the workspace, root, and workspace
  access. Available as the Sandbox tab, a header badge, `GET /api/sandbox`,
  `POST /api/sandbox/check` and `python -m app sandbox`.
- CI: a real Docker sandbox test, and the compose job fails if the sandbox is
  not isolated or can reach the agent API.
- Issue and pull request templates.

## [1.1.0] (not tagged yet)

### Added
- Cost control: every model reply's tokens are counted (real numbers from Groq's
  `usage` block, clearly labelled estimates on the keyless mock model).
- Per-run token and dollar budgets (`MAX_TOKENS_PER_RUN`, `MAX_COST_PER_RUN_USD`,
  `--max-tokens`, `--max-cost`, `max_tokens` / `max_cost_usd` on `POST /run`).
  A run that goes over stops before running the tools the model just proposed,
  and is saved with the new status `over_budget`.
- Live token and cost meter in the web UI, tokens and cost in the History tab,
  and a new Usage tab (totals, tokens per day, five most expensive runs).
- `GET /api/usage` and `python -m app usage [DAYS]`.
- Optional prices (`PRICE_INPUT_PER_MTOK`, `PRICE_OUTPUT_PER_MTOK`); without
  them cost is reported as unknown instead of guessed.
- One-command quick start: `docker compose up --build` (app + Postgres, no key),
  checked by a new `docker` CI job on every pull request.

### Changed
- `runs` table gains `input_tokens`, `output_tokens`, `cost_usd` and
  `usage_estimated`. Existing databases are upgraded automatically by
  `python scripts/migrate.py` or on server start.

## [1.0.0]

### Added
- Hand-written agent loop with tools (`run_code`, `read_file`, `write_file`,
  `web_search`), circuit breaker, iteration cap and long-term vector memory.
- Human-in-the-loop approvals for side-effecting tools, saved run history with
  replay, and a fix so `run_code` no longer sees server secrets.
