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

- `run_code` runs in a separate Python process in isolated mode (`-I`), with a
  wall-clock timeout, a CPU time limit, the workspace as its working directory,
  and a **minimal environment** (no API keys or database URL from the server).
- File tools are confined to the workspace directory (path traversal is refused).
- **Approval mode** can require a human "yes" before any side-effecting tool
  runs. It fails closed: no approver, an approver error, or a timeout all count
  as "rejected".
- The API binds to `127.0.0.1` by default and has **no authentication**.

What it does not do yet (do not rely on it for these):

- `run_code` is not a container or microVM. The code can still read files the
  server's OS user can read and can open network connections.
- Exposing the API beyond localhost lets anyone run code on your machine.
  Keep `API_HOST=127.0.0.1` unless you put it behind your own auth.

## Supported versions

Only the latest commit on `main` receives fixes.
