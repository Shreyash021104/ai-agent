"""Who may talk to the agent API.

The API can run code, write files and approve tool calls, so it has to know who
is asking. Three layers, all in one middleware (see `guard` below):

1. Host check (DNS rebinding). A web page on another site can point its own
   domain at 127.0.0.1 and then send requests to Loop "from the same origin".
   The browser still sends that page's domain in the Host header, so without an
   access token Loop only answers requests addressed to a loopback name
   (localhost, 127.0.0.1, [::1]) or a name listed in ALLOWED_HOSTS.

2. Origin check (cross-site requests). A state-changing request (POST, DELETE,
   ...) that carries an Origin header must come from the page Loop itself served
   (same host and port), or from an origin in ALLOWED_ORIGINS. Anything else gets
   403, so another site cannot make your browser start runs or approve calls.

3. Access token (optional, required to serve beyond this machine). With
   API_TOKEN set, every API request needs either `Authorization: Bearer <token>`
   or the session cookie the login form sets. The cookie holds an HMAC of the
   token, not the token, is HttpOnly and SameSite=Strict, and stops working as
   soon as the token changes. Failed logins are rate limited per client address.

`python -m app api` refuses to listen on a non-loopback address without a token
(set ALLOW_NO_AUTH=1 only when something else in front, such as docker compose
publishing on 127.0.0.1, keeps it private).
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .config import cfg

COOKIE = "loop_session"
MIN_TOKEN_LENGTH = 16
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Reachable without a token: the page itself (it shows the login form), the
# health probe, and the login/logout/status endpoints.
PUBLIC_PATHS = frozenset({"/", "/healthz", "/api/auth", "/api/login", "/api/logout"})
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 60.0


def _split_csv(raw: str) -> frozenset[str]:
    return frozenset(p.strip().lower() for p in raw.split(",") if p.strip())


def host_name(host_header: str) -> str:
    """'Example.com:8095' -> 'example.com'; '[::1]:8095' -> '::1'."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h[1:]
    if h.count(":") == 1:
        return h.split(":", 1)[0]
    return h


def is_loopback(name: str) -> bool:
    name = host_name(name)
    if name in LOOPBACK_NAMES or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def generate_token() -> str:
    """A fresh random token (43 URL-safe characters, 256 bits)."""
    return secrets.token_urlsafe(32)


@dataclass
class Policy:
    token: str = ""
    allowed_hosts: frozenset[str] = frozenset()
    allowed_origins: frozenset[str] = frozenset()
    _failures: dict = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def from_config(cls) -> "Policy":
        return cls(token=cfg.api_token, allowed_hosts=_split_csv(cfg.allowed_hosts),
                   allowed_origins=_split_csv(cfg.allowed_origins))

    # -- settings ---------------------------------------------------------
    @property
    def required(self) -> bool:
        return bool(self.token)

    def problem(self) -> str | None:
        """A reason the settings are unsafe to start with, or None."""
        if self.token and len(self.token) < MIN_TOKEN_LENGTH:
            return (f"API_TOKEN is too short ({len(self.token)} characters; need at least "
                    f"{MIN_TOKEN_LENGTH}). Make one with: python -m app token")
        return None

    def describe(self) -> dict:
        return {"token_required": self.required,
                "allowed_hosts": "any (token required)" if self.required and not self.allowed_hosts
                else sorted(LOOPBACK_NAMES | self.allowed_hosts),
                "extra_origins": sorted(self.allowed_origins)}

    # -- checks -----------------------------------------------------------
    def host_ok(self, host_header: str) -> bool:
        name = host_name(host_header)
        if not name:
            return False
        if "*" in self.allowed_hosts or name in self.allowed_hosts:
            return True
        if is_loopback(name):
            return True
        # With a token, a rebinding page gains nothing: it has neither the token
        # nor the cookie (cookies belong to the real host name). So any host
        # name is fine unless the operator listed specific ones.
        return self.required and not self.allowed_hosts

    def origin_ok(self, origin: str | None, host_header: str) -> bool:
        if origin is None:
            return True  # not sent by a browser making a cross-site request
        origin = origin.strip().lower()
        if origin == "null":
            return False  # sandboxed iframes, file:// pages, some redirects
        if origin in self.allowed_origins:
            return True
        netloc = urlsplit(origin).netloc
        return bool(netloc) and netloc == (host_header or "").strip().lower()

    def session_value(self) -> str:
        return hmac.new(self.token.encode(), b"loop-session-v1", hashlib.sha256).hexdigest()

    def token_ok(self, authorization: str | None, cookie: str | None) -> bool:
        if not self.required:
            return True
        if authorization and authorization[:7].lower() == "bearer ":
            if hmac.compare_digest(authorization[7:].strip().encode(), self.token.encode()):
                return True
        if cookie and hmac.compare_digest(cookie.encode(), self.session_value().encode()):
            return True
        return False

    def check_login(self, client: str, token: str) -> tuple[bool, str | None]:
        """(ok, error). Too many failures from one address in a minute -> locked out."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(client, []) if now - t < LOGIN_WINDOW_SECONDS]
            if len(recent) >= LOGIN_MAX_FAILURES:
                self._failures[client] = recent
                return False, "too many failed logins; wait a minute and try again"
            if self.required and hmac.compare_digest(token.encode(), self.token.encode()):
                self._failures.pop(client, None)
                return True, None
            recent.append(now)
            self._failures[client] = recent
            # Keep the table small even under a spray of addresses.
            if len(self._failures) > 10_000:
                self._failures.clear()
        return False, "wrong token" if self.required else "this server has no token set"

    def refusal(self, method: str, path: str, headers) -> tuple[int, str] | None:
        """(status, message) if the request must be refused, else None."""
        host = headers.get("host", "")
        if not self.host_ok(host):
            return 403, (f"host '{host_name(host)}' is not allowed. Without API_TOKEN Loop only "
                         "answers on localhost; add the name to ALLOWED_HOSTS or set API_TOKEN")
        if method.upper() not in SAFE_METHODS and not self.origin_ok(headers.get("origin"), host):
            return 403, "cross-site request refused (Origin does not match this server)"
        if path not in PUBLIC_PATHS and not self.token_ok(headers.get("authorization"),
                                                          _cookie(headers.get("cookie", ""))):
            return 401, "login required: send 'Authorization: Bearer <API_TOKEN>' or sign in at /"
        return None


def _cookie(raw: str) -> str | None:
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return None


def bind_problem(host: str, policy: Policy) -> str | None:
    """Why `python -m app api` should not start on `host`, or None."""
    if policy.problem():
        return policy.problem()
    if policy.required or is_loopback(host) or cfg.allow_no_auth:
        return None
    return (f"refusing to listen on {host} without an access token: anyone who can reach this "
            "address could run code and approve tool calls. Set API_TOKEN (make one with "
            "`python -m app token`), or bind to 127.0.0.1, or set ALLOW_NO_AUTH=1 if a proxy "
            "or firewall in front keeps it private.")


SECURITY_HEADERS = {
    # The approval buttons must not be clickable through someone else's frame.
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

policy = Policy.from_config()
