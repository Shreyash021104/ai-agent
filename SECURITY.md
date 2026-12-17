# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's private
vulnerability reporting instead: the **Security** tab of this repository, then
**Report a vulnerability**. If that button is not shown, open an issue titled
"Security contact request" with no details, and the maintainer will reach out
privately. You should get a first reply within 7 days.

## What this project is, and is not

Loop runs code that a language model writes. Treat it as a learning and
prototyping tool, not a hardened sandbox.

What the project does today:

- `run_code` runs in a sandbox chosen with `SANDBOX`:
  - `process` (default outside Docker): a separate Python process in isolated
    mode (`-I`) with a wall-clock timeout, a CPU limit and a **minimal
    environment** (no API keys or database URL). Not isolated: it can use the
    network and write anywhere the server's user can.
  - `docker`: a fresh container per snippet with `--network none`,
    `--read-only`, `--cap-drop ALL`, `no-new-privileges`, memory, CPU and
    process limits, only the workspace mounted, and a non-root user. A snippet
    that times out has its container killed.
  - `remote` (used by `docker compose up`): a separate sandbox container on an
    internal Docker network with no route to the internet, read-only root
    filesystem, no capabilities and no secrets. The API refuses requests whose
    source address is the sandbox, so code cannot drive the agent.
  - `python -m app sandbox`, the Sandbox tab and `POST /api/sandbox/check` run a
    probe inside the sandbox and report what it could do. CI runs it against
    the compose stack on every pull request.
- MCP servers (from `mcp.json`) run as local child processes with only PATH,
  HOME, locale and the variables listed for them; the app's secrets are not
  passed. Their tools ask first in approval mode unless the server is marked
  trusted and the tool declares itself read-only. A server you add can do
  anything your user account can, so only add servers you would run yourself.
- File tools are confined to the workspace directory (path traversal is refused).
- **Approval mode** can require a human "yes" before any side-effecting tool
  runs. It fails closed: no approver, an approver error, or a timeout all count
  as "rejected".
  - Edited arguments are validated against the tool's schema on the server (and
    again inside the agent loop) and capped at 20,000 characters; an edit can
    not switch the tool being called. The model is told the arguments changed.
  - "Always allow" rules are scoped to one session, stored in Postgres
    (`approval_rules`), listed and revocable in the UI, API and CLI, and every
    auto-approved call is still recorded in the run's trace.
  - "Always allow" is refused for `run_code` unless the sandbox is isolated,
    and a saved `run_code` rule is ignored if isolation is later turned off.
- **Access control** (`app/auth.py`), on every request:
  - Host check against DNS rebinding: without `API_TOKEN`, only requests
    addressed to localhost, 127.0.0.1, [::1] or a name in `ALLOWED_HOSTS` are
    answered.
  - Origin check: POST, DELETE and other state-changing requests from another
    site's page get 403 (`ALLOWED_ORIGINS` adds trusted front ends).
  - Optional token (`API_TOKEN`, at least 16 characters; `python -m app token`
    makes a 256-bit one): every API request needs `Authorization: Bearer` or
    the sign-in cookie (HttpOnly, SameSite=Strict, an HMAC of the token, invalid
    once the token changes). Token comparisons are constant time. Failed logins
    are limited to 10 per minute per client address.
  - `python -m app api` refuses to bind a non-loopback address without a token
    unless `ALLOW_NO_AUTH=1`.
  - Responses carry `X-Frame-Options: DENY`, `frame-ancestors 'none'`,
    `nosniff` and `no-referrer`, so the approval UI cannot be clickjacked.
- The API binds to `127.0.0.1` by default.
- **Long-term memory**: a run recalls only its own session's memories plus ones
  saved for every session (`MEMORY_SCOPE`), only runs that finish normally are
  saved (`REMEMBER_RUNS`), and secrets matching common key formats or
  `password=`/`token=`/`Bearer` patterns are replaced with `[redacted]` before
  saving. Every memory can be seen, edited and deleted in the Memory tab, API
  and CLI; bulk delete refuses to run without a filter.

What it does not do yet (do not rely on it for these):

- With `SANDBOX=process` (the default for `python -m app`), the code can read
  files the server's OS user can read and can open network connections.
- Containers share the host kernel; they are not a microVM. For hostile,
  multi-tenant workloads use gVisor or a microVM runtime in front of the sandbox.
- With `SANDBOX=docker`, the agent needs access to the Docker daemon, which is
  root-equivalent on that machine. Do not run the agent itself in a container
  with the Docker socket mounted; use `docker compose up` (remote mode) instead.
- There is one shared token: no user accounts, roles or audit of who approved.
- Memory redaction is pattern based. A secret in an unusual format can still be
  saved; check the Memory tab and forget it. Sessions are a convenience, not a
  security boundary: anyone with API access can read every session's memories.
- Loop does not serve HTTPS. Beyond your own network, put a TLS proxy (Caddy,
  nginx) in front, or the token and cookie travel in clear text.
- `ALLOW_NO_AUTH=1` (set by `docker compose`, which publishes on 127.0.0.1
  only) turns off the bind refusal. If you publish the port elsewhere, set
  `API_TOKEN` too.

## Supported versions

Only the latest commit on `main` receives fixes.
