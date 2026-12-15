"""Where model-written code runs.

`run_code` hands its snippet to a sandbox. There are three, picked with the
SANDBOX setting:

  process  The default for a plain `python -m app ...` on your machine. A child
           Python process with a scrubbed environment, a CPU limit and a timeout.
           It is NOT isolated: it can use the network and write anywhere your
           user can. Fine for trying things out, not for untrusted tasks.
  docker   Every snippet runs in a fresh, throwaway container: no network,
           read-only root filesystem, all Linux capabilities dropped, no new
           privileges, memory / CPU / process limits, and only the workspace
           folder mounted. Needs Docker on the machine that runs the agent.
  remote   Snippets are sent over HTTP to a separate sandbox service (see
           app/sandbox_server.py). `docker compose up` uses this: the sandbox
           container sits on an internal network with no route to the internet
           and holds no secrets.

`self_check()` runs a small probe inside whichever sandbox is configured and
reports, in plain words, what model-written code can and cannot do there. The UI
(Sandbox tab), the API (POST /api/sandbox/check) and the CLI
(`python -m app sandbox`) all show it.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from typing import Optional

import httpx

from .config import cfg

MAX_CODE_BYTES = 64_000


class SandboxError(Exception):
    """The sandbox itself could not run the code (not the code failing)."""


@dataclass
class ExecResult:
    stdout: str
    stderr: str
    returncode: int
    timed_out: bool = False


def sandbox_env(home: str) -> dict[str, str]:
    """The ONLY environment variables model-written code gets to see.

    The server's own environment holds secrets (GROQ_API_KEY, DATABASE_URL with
    its password). Code the model writes can be steered by anything it read, for
    example a web search result, so it must never inherit them."""
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "TMPDIR": "/tmp",
            "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}


class Sandbox:
    name = "base"
    isolated = False

    def run(self, code: str, timeout: float) -> ExecResult:  # pragma: no cover
        raise NotImplementedError

    def describe(self) -> dict:
        return {"mode": self.name, "isolated": self.isolated, "summary": self.summary()}

    def summary(self) -> str:  # pragma: no cover
        return ""


def _check_code(code: str) -> None:
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise SandboxError(f"code is larger than {MAX_CODE_BYTES} bytes")


# ── process ────────────────────────────────────────────────────────────────
class ProcessSandbox(Sandbox):
    name = "process"
    isolated = False

    def __init__(self, workdir: str, cpu_seconds: int = 5):
        self.workdir = workdir
        self.cpu_seconds = cpu_seconds

    def summary(self) -> str:
        return ("Local process on this machine. Secrets are removed from its environment, "
                "but it can use the network and write outside the workspace.")

    def run(self, code: str, timeout: float) -> ExecResult:
        _check_code(code)
        os.makedirs(self.workdir, exist_ok=True)
        cpu = self.cpu_seconds

        def limits():  # best effort; the wall-clock timeout is the hard stop
            try:
                resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
            except Exception:  # noqa: BLE001
                pass

        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", code],  # -I: isolated mode (no env/user site)
                capture_output=True, text=True, timeout=timeout, cwd=self.workdir,
                env=sandbox_env(self.workdir),
                preexec_fn=limits if os.name != "nt" else None,
            )
        except subprocess.TimeoutExpired as e:
            return ExecResult(_text(e.stdout), _text(e.stderr), -1, timed_out=True)
        return ExecResult(proc.stdout or "", proc.stderr or "", proc.returncode)


def _text(b) -> str:
    if b is None:
        return ""
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else b


# ── docker ─────────────────────────────────────────────────────────────────
class DockerSandbox(Sandbox):
    name = "docker"
    isolated = True
    CONTAINER_WORKDIR = "/workspace"

    def __init__(self, workdir: str, image: str, *, memory: str = "256m", cpus: str = "1",
                 pids: int = 64, docker_bin: str = "docker"):
        self.workdir = workdir
        self.image = image
        self.memory = memory
        self.cpus = cpus
        self.pids = pids
        self.docker_bin = docker_bin

    def summary(self) -> str:
        return (f"Fresh Docker container per snippet ({self.image}): no network, read-only "
                f"filesystem except the workspace, no capabilities, {self.memory} memory, "
                f"{self.pids} processes max.")

    def user(self) -> str:
        """Run as the caller's own uid so files written to the workspace stay
        theirs. Never as root: if the agent itself runs as root, use nobody."""
        uid = os.getuid() if hasattr(os, "getuid") else 65534
        gid = os.getgid() if hasattr(os, "getgid") else 65534
        return "65534:65534" if uid == 0 else f"{uid}:{gid}"

    def command(self, container_name: str) -> list[str]:
        env = sandbox_env(self.CONTAINER_WORKDIR)
        cmd = [self.docker_bin, "run", "--rm", "-i", "--name", container_name,
               "--network", "none",
               "--read-only",
               "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",
               "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges",
               "--pids-limit", str(self.pids),
               "--memory", self.memory, "--memory-swap", self.memory,
               "--cpus", str(self.cpus),
               "--user", self.user(),
               "--workdir", self.CONTAINER_WORKDIR,
               "-v", f"{os.path.realpath(self.workdir)}:{self.CONTAINER_WORKDIR}:rw"]
        for k, v in env.items():
            cmd += ["-e", f"{k}={v}"]
        # The code arrives on stdin, so it never shows up in `ps` or the
        # container's command line, and has no argv length limit.
        return cmd + [self.image, "python", "-I", "-"]

    def run(self, code: str, timeout: float) -> ExecResult:
        _check_code(code)
        if shutil.which(self.docker_bin) is None:
            raise SandboxError(f"SANDBOX=docker but {self.docker_bin!r} is not installed")
        os.makedirs(self.workdir, exist_ok=True)
        name = f"loop-sbx-{uuid.uuid4().hex[:12]}"
        try:
            proc = subprocess.run(self.command(name), input=code, capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            # Killing the docker CLI does not stop the container; remove it by
            # name (rm -f kills and removes in one step, so nothing is left).
            subprocess.run([self.docker_bin, "rm", "-f", name], capture_output=True, timeout=30)
            return ExecResult(_text(e.stdout), _text(e.stderr), -1, timed_out=True)
        # 125 = docker itself failed (no daemon, image missing, bad flag).
        if proc.returncode == 125:
            raise SandboxError("docker could not start the sandbox: "
                               + (proc.stderr or "").strip()[-500:])
        return ExecResult(proc.stdout or "", proc.stderr or "", proc.returncode)


# ── remote ─────────────────────────────────────────────────────────────────
class RemoteSandbox(Sandbox):
    name = "remote"
    isolated = True

    def __init__(self, url: str, token: str = ""):
        self.url = url.rstrip("/")
        self.token = token

    def summary(self) -> str:
        return (f"Separate sandbox service at {self.url}. With docker compose it has no route "
                "to the internet, a read-only filesystem except the workspace, and no secrets.")

    def run(self, code: str, timeout: float) -> ExecResult:
        _check_code(code)
        headers = {"authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            r = httpx.post(f"{self.url}/run", json={"code": code, "timeout": timeout},
                           headers=headers, timeout=timeout + 10)
        except httpx.HTTPError as e:
            raise SandboxError(f"sandbox service unreachable at {self.url}: {e}")
        if r.status_code != 200:
            raise SandboxError(f"sandbox service said {r.status_code}: {r.text[:300]}")
        d = r.json()
        return ExecResult(d.get("stdout", ""), d.get("stderr", ""), int(d.get("returncode", -1)),
                          bool(d.get("timed_out")))


# ── selection ──────────────────────────────────────────────────────────────
MODES = ("process", "docker", "remote")


def get_sandbox(mode: Optional[str] = None) -> Sandbox:
    mode = (mode or cfg.sandbox or "process").strip().lower()
    ws = os.path.realpath(cfg.workspace_dir)
    if mode == "process":
        return ProcessSandbox(ws)
    if mode == "docker":
        return DockerSandbox(ws, cfg.sandbox_image, memory=cfg.sandbox_memory,
                             cpus=cfg.sandbox_cpus, pids=cfg.sandbox_pids)
    if mode == "remote":
        if not cfg.sandbox_url:
            raise SandboxError("SANDBOX=remote needs SANDBOX_URL")
        return RemoteSandbox(cfg.sandbox_url, cfg.sandbox_token)
    raise SandboxError(f"unknown SANDBOX={mode!r}; use one of {', '.join(MODES)}")


# ── self check ─────────────────────────────────────────────────────────────
# Runs INSIDE the sandbox. Prints one JSON line describing what it could do.
PROBE = r'''
import json, os, socket, uuid
out = {}
def tcp(host, port):
    try:
        s = socket.create_connection((host, port), timeout=3); s.close(); return "reached"
    except Exception as e:
        return type(e).__name__
out["internet"] = tcp("1.1.1.1", 443)
try:
    socket.getaddrinfo("example.com", 443); out["dns"] = "resolved"
except Exception as e:
    out["dns"] = type(e).__name__
words = ("KEY", "TOKEN", "SECRET", "PASSWORD", "DATABASE_URL")
# GPG_KEY is set by the official python image: the public fingerprint used to
# verify the Python download, not a secret.
public = {"GPG_KEY"}
out["secret_env"] = sorted(k for k in os.environ
                           if k not in public and any(w in k.upper() for w in words))
name = ".loop-probe-" + uuid.uuid4().hex[:8]
def can_write(d):
    p = os.path.join(d, name)
    try:
        with open(p, "w") as f: f.write("x")
        os.remove(p); return True
    except Exception:
        return False
cwd = os.getcwd()
out["workspace_writable"] = can_write(cwd)
outside = [d for d in (os.path.dirname(cwd), "/usr", "/etc") if d and d != cwd]
out["outside_writable"] = [d for d in outside if can_write(d)]
out["uid"] = os.getuid() if hasattr(os, "getuid") else None
print(json.dumps(out))
'''


def self_check(sb: Optional[Sandbox] = None, timeout: float = 20) -> dict:
    """Probe the sandbox and turn what the probe saw into pass / fail checks."""
    sb = sb or get_sandbox()
    report = {**sb.describe(), "ok": False, "checks": [], "error": None}
    try:
        res = sb.run(PROBE, timeout)
    except SandboxError as e:
        report["error"] = str(e)
        return report
    line = (res.stdout or "").strip().splitlines()[-1:] or [""]
    try:
        seen = json.loads(line[0])
    except (json.JSONDecodeError, IndexError):
        report["error"] = ("probe did not finish: "
                           + ("timed out" if res.timed_out else (res.stderr or "no output")[-300:]))
        return report

    def check(name, ok, detail, kind="isolation"):
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail, "kind": kind})

    net_blocked = seen["internet"] != "reached"
    check("No internet access", net_blocked,
          "connecting to 1.1.1.1:443 failed (" + seen["internet"] + ")" if net_blocked
          else "code can open connections to the internet")
    check("No secrets in environment", not seen["secret_env"],
          "no secret-looking variables" if not seen["secret_env"]
          else "visible: " + ", ".join(seen["secret_env"]))
    check("Cannot write outside the workspace", not seen["outside_writable"],
          "parent folder, /usr and /etc are read-only" if not seen["outside_writable"]
          else "writable: " + ", ".join(seen["outside_writable"]))
    check("Not running as root", seen.get("uid") not in (0,),
          f"uid {seen.get('uid')}")
    check("Workspace is usable", seen["workspace_writable"],
          "code can read and write files the agent saved" if seen["workspace_writable"]
          else "the workspace is not writable from inside the sandbox (if the agent runs as "
               "root, the sandbox runs as 'nobody': run the agent as a normal user or make "
               "the workspace folder writable)", kind="usability")
    report["probe"] = seen
    # "ok" means isolated: every isolation check passed. Usability problems are
    # reported but do not make the sandbox less safe.
    report["ok"] = all(c["ok"] for c in report["checks"] if c["kind"] == "isolation")
    report["usable"] = all(c["ok"] for c in report["checks"] if c["kind"] == "usability")
    return report
