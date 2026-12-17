"""Environment-driven configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    database_url: str = os.getenv("DATABASE_URL", "postgres://localhost:5432/agentdb")
    api_host: str = os.getenv("API_HOST", "127.0.0.1")
    api_port: int = int(os.getenv("API_PORT", "8095"))

    # Access control (see app/auth.py). API_TOKEN turns on login; it is needed
    # to serve beyond this machine. Without it, only requests addressed to
    # localhost (or a name in ALLOWED_HOSTS) are answered.
    api_token: str = os.getenv("API_TOKEN", "")
    allowed_hosts: str = os.getenv("ALLOWED_HOSTS", "")
    allowed_origins: str = os.getenv("ALLOWED_ORIGINS", "")
    allow_no_auth: bool = os.getenv("ALLOW_NO_AUTH", "") in ("1", "true", "yes")

    # LLM: with no GROQ_API_KEY the agent runs on the deterministic MockLLM, so the
    # whole thing is demo-able and testable with zero external setup.
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_model: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")

    # Agent guardrails
    max_iterations: int = int(os.getenv("MAX_ITERATIONS", "12"))
    circuit_breaker_threshold: int = int(os.getenv("CIRCUIT_BREAKER_THRESHOLD", "3"))
    tool_timeout_seconds: float = float(os.getenv("TOOL_TIMEOUT_SECONDS", "10"))

    # Human-in-the-loop approval. Comma-separated tool names that need a human
    # "yes" before they run ("*" = every side-effecting tool). Empty = off.
    # The web UI can also switch approval on per run.
    require_approval: str = os.getenv("REQUIRE_APPROVAL", "")
    # How long a run waits for a decision before treating it as "rejected".
    approval_timeout_seconds: float = float(os.getenv("APPROVAL_TIMEOUT_SECONDS", "300"))

    # Cost control. Prices are US dollars per million tokens, copied from your
    # provider's pricing page; empty = unknown (cost is shown as unknown, never
    # guessed). Budgets cap each run: 0 / empty = no cap. A run that goes over
    # stops before running any more tools.
    price_input_per_mtok: str = os.getenv("PRICE_INPUT_PER_MTOK", "")
    price_output_per_mtok: str = os.getenv("PRICE_OUTPUT_PER_MTOK", "")
    max_tokens_per_run: int = int(os.getenv("MAX_TOKENS_PER_RUN", "0") or 0)
    max_cost_per_run_usd: str = os.getenv("MAX_COST_PER_RUN_USD", "")

    # Where run_code executes model-written code: "process" (local child
    # process, not isolated), "docker" (fresh locked-down container per snippet)
    # or "remote" (a separate sandbox service at SANDBOX_URL; docker compose
    # uses this). See app/sandbox.py.
    sandbox: str = os.getenv("SANDBOX", "process")
    sandbox_image: str = os.getenv("SANDBOX_IMAGE", "python:3.12-slim")
    sandbox_memory: str = os.getenv("SANDBOX_MEMORY", "256m")
    sandbox_cpus: str = os.getenv("SANDBOX_CPUS", "1")
    sandbox_pids: int = int(os.getenv("SANDBOX_PIDS", "64"))
    sandbox_url: str = os.getenv("SANDBOX_URL", "")
    sandbox_token: str = os.getenv("SANDBOX_TOKEN", "")

    # Scoped workspace for file tools + code execution.
    workspace_dir: str = os.getenv("WORKSPACE_DIR", os.path.join(os.getcwd(), "workspace"))

    # Memory retrieval
    memory_top_k: int = int(os.getenv("MEMORY_TOP_K", "3"))
    # Which memories a run may recall: "session" (its own session's memories plus
    # global ones you added for every session) or "all" (every session's memories,
    # the behaviour before 1.6.0).
    memory_scope: str = os.getenv("MEMORY_SCOPE", "session")
    # Which finished runs are saved as memories: "done" (only runs that finished
    # normally), "all" (also halted, over-budget and rejected runs) or "off".
    remember_runs: str = os.getenv("REMEMBER_RUNS", "done")


cfg = Config()
