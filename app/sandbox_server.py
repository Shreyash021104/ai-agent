"""A tiny HTTP service that runs code snippets, meant to live in its own locked
down container (see docker-compose.yml, service `sandbox`).

    python -m app.sandbox_server            # listens on SANDBOX_LISTEN (0.0.0.0:8096)

POST /run  {"code": "...", "timeout": 10}  ->  {"stdout", "stderr", "returncode", "timed_out"}
GET  /health                                ->  {"ok": true}

Standard library only, so the container needs nothing extra. If SANDBOX_TOKEN is
set, /run requires `Authorization: Bearer <token>`. The service itself holds no
secrets: the database URL and API keys stay in the app container.
"""
from __future__ import annotations

import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from .sandbox import MAX_CODE_BYTES, ProcessSandbox, SandboxError

MAX_TIMEOUT = 60.0


def make_handler(workdir: str, token: str = ""):
    sb = ProcessSandbox(workdir)

    class Handler(BaseHTTPRequestHandler):
        server_version = "loop-sandbox"
        sys_version = ""

        def log_message(self, fmt, *args):  # quiet: one line per request to stderr
            sys.stderr.write("sandbox: " + (fmt % args) + "\n")

        def _send(self, status: int, body: dict) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path != "/run":
                return self._send(404, {"error": "not found"})
            if token:
                got = self.headers.get("authorization", "")
                if not hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
                    return self._send(401, {"error": "bad or missing token"})
            try:
                n = int(self.headers.get("content-length") or 0)
            except ValueError:
                n = -1
            if n <= 0 or n > MAX_CODE_BYTES * 2:
                return self._send(413 if n > 0 else 400, {"error": "body missing or too large"})
            try:
                body = json.loads(self.rfile.read(n))
                code = body["code"]
                timeout = float(body.get("timeout", 10))
                if not isinstance(code, str):
                    raise TypeError("code must be a string")
            except (ValueError, KeyError, TypeError) as e:
                return self._send(400, {"error": f"bad request: {e}"})
            timeout = max(0.5, min(timeout, MAX_TIMEOUT))
            try:
                res = sb.run(code, timeout)
            except SandboxError as e:
                return self._send(400, {"error": str(e)})
            self._send(200, {"stdout": res.stdout[-20000:], "stderr": res.stderr[-20000:],
                             "returncode": res.returncode, "timed_out": res.timed_out})

    return Handler


def serve(host: str, port: int, workdir: str, token: str = "") -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(workdir, token))
    srv.daemon_threads = True
    return srv


def main(argv: Optional[list[str]] = None) -> None:
    listen = os.getenv("SANDBOX_LISTEN", "0.0.0.0:8096")
    host, _, port = listen.rpartition(":")
    workdir = os.getenv("WORKSPACE_DIR", "/data/workspace")
    token = os.getenv("SANDBOX_TOKEN", "")
    srv = serve(host or "0.0.0.0", int(port), workdir, token)
    print(f"sandbox listening on {listen}, workspace {workdir}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
