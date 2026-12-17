# Loop: company operating document

**Product:** Loop (repo `ai-agent`). Name is provisional; see Open decisions.
**One-line pitch:** a tool-calling AI agent whose whole loop fits in one readable file,
that asks before it acts, remembers past runs, and runs with no API key.

## Problem

Developers learning or prototyping agents pick a framework and the important parts
(the tool-call loop, failure handling, when to ask a human) disappear inside it. When
the agent misbehaves, they cannot see why, and they cannot stop it before it runs code
or writes files.

## Target user

A Python developer who wants to understand and own an agent loop: students and job
seekers building AI portfolios, and engineers prototyping an internal agent before
committing to a framework.

## Competitors and how we differ

| Product | What it offers | How Loop differs |
|---|---|---|
| OpenAI Agents SDK | `needs_approval` on tools; the run pauses with interruptions you approve or reject, then resume from a serialized RunState [1]; `always_approve` / `always_reject` persist a decision for the same tool, no documented argument editing [14] | Loop is a single small loop you can read and modify; approvals stream live to a built-in UI; edit before approve; works keyless |
| LangChain HumanInTheLoopMiddleware | approve, edit ("Modify the tool arguments before execution"), reject, respond; `allowed_decisions` per tool [13] | Loop has the same edit, plus per-session "always allow" that is refused for unisolated code |
| Microsoft Agent Framework | Tool approval: the run returns a request instead of an answer, the caller passes the decision back in a new run [2] | Same idea, no framework to learn; decision happens inside the same streaming run |
| LangGraph / LangChain | Interrupts for human-in-the-loop with checkpointing (docs page could not be fetched this meeting; not verified in detail) | Loop has no graph abstraction and no checkpointer; easier to read, less durable across restarts |
| pydantic-ai | `UsageLimits` caps requests, tokens and cost per run and raises `UsageLimitExceeded` [9] | Loop shows the meter live in a UI, keeps per-run usage in history, and stops before proposed tools run |
| MCP support (several SDKs) | OpenAI Agents SDK [16], LangChain [17], pydantic-ai [18] and smolagents [19] all document MCP tool support | Loop's MCP client is hand-written and small; MCP tools ask first unless the user marks the server trusted and the tool is read-only, per the spec [15] |
| Jupyter Server / MLflow (local web tools that run code) | Jupyter: token auth "on by default" [20]; MLflow 3.5+: allowed-hosts, CORS origins and X-Frame-Options middleware against DNS rebinding [21] | Loop now does both: Host and Origin checks by default, token login when served beyond localhost |
| smolagents | Local executor plus remote executors (Docker, E2B, Modal, Blaxel); its docs warn no local Python sandbox is fully secure [11] | Loop ships a Docker and a compose sandbox with no paid service, and a probe that shows what code can actually do |
| mem0 / Letta (agent memory) | mem0: `delete`, `batch_delete`, `delete_all` (errors with no filter) [25]; Letta's old ADE let you "View and edit" core memory blocks (now deprecated for a new web app) [26] | Loop's memory is inspectable in the same UI that runs the agent: forget a recalled memory from the run feed, scoped per session, secrets redacted before saving |
| CrewAI | Users have asked how to get approval *before* a tool runs; `human_input=true` asked after execution (forum, March 2025) [3] | Loop gates the call before execution and fails closed |

## Business model

Free and open source (MIT). No hosted offering. Value to Shreyash: a portfolio project
that demonstrates agent engineering. A possible later path is a paid hosted sandbox,
not planned.

User running cost: keyless mode costs nothing. Since 1.1.0 every run records its tokens.
Measured on 2026-12-14 in keyless mode: the built-in demo task used about 1,800 to 2,400
*estimated* tokens per run (4 model calls; it grows as recalled memories are added to the
prompt). A real Groq figure still needs one run with a real key; no Groq price was verified
this meeting (the pricing page's table did not render when fetched).
MCP cost (measured 2026-12-16): the bundled example server took 22 ms to start and list tools,
and 0.11 ms median per call over 200 calls; no paid service, no new runtime dependency.
Access control cost (measured 2026-12-17): the Host, Origin and token check takes about 1.5
microseconds per request (100,000 calls); no new dependency.
Memory cost (measured 2026-12-18): with 10,000 memories over 100 sessions, recall took 786 ms per
run unscoped and 9.7 ms scoped to one session (median of 5); redaction adds 19.6 microseconds per
saved memory. Not saving failed runs also keeps their text out of later prompts (fewer tokens).
Sandbox cost (measured 2026-12-15): the Docker sandbox is free and added about 0.2 s per code
snippet (0.20 s median vs 0.013 s for a plain subprocess, 5 runs each); no paid sandbox service.

## Status table (updated 2026-12-18 04:10 IST)

| Seat | Status | Top risk |
|---|---|---|
| CEO | Memory you control shipped; the "long-term memory" promise is now visible | No release yet, so nobody can `docker run` it |
| CPO | Memory tab, forget from the run feed, per-run opt out | Memory not yet deduplicated or summarized |
| CTO | 152 tests; scoped recall 9.7 ms at 10k memories | Tool calls still sequential (next meeting's default) |
| CISO | Cross-session recall and failed-run poisoning fixed; secrets redacted | Redaction is pattern based; sessions are not a security boundary |
| COO | CI compose step proves memory rules in the container | Tag still not pushed |
| CMO | README memory section with 2 real screenshots | Name "Loop" collides with Microsoft Loop |
| CFO | Recall and redaction cost measured | No measured Groq cost yet (needs a real key run) |
| GC | Real delete, bulk delete per session; no new dependency | Name not trademark-checked |

## Roadmap (prioritized)

1. [x] Human-in-the-loop approvals for side-effecting tools, with UI, CLI and API [CPO]
2. [x] Saved run history with trace replay [CTO]
3. [x] Docker compose one-command quick start (app + Postgres), no key needed [COO]
4. [x] Per-run token and cost accounting with token/dollar budgets, live meter, Usage tab [CFO]
4b. [ ] First measured Groq cost number (needs Shreyash's key) [CFO]
5. [x] Container sandbox for `run_code` (no network, read-only FS), compose sandbox service, self check [CISO]
6. [x] "Always allow this tool for this session" option and editable arguments before approval [CPO]
6b. [ ] Argument-pattern rules (for example allow write_file only under `reports/`) and "always reject" [CPO]
7. [ ] Parallel tool calls when the model proposes several (default for the next meeting) [CTO]
8. [x] Access control: Host/Origin checks, optional API token with sign-in, bind refusal [CISO]
9. [x] Tools from MCP servers (stdio), with Tools tab, API, CLI and approval gating [CPO]
9b. [ ] Remote MCP servers over HTTP, and MCP in docker compose [CPO]
10. [ ] Neural embedder option + pgvector HNSW for memory [CTO]
11. [x] Memory you control: Memory tab, API and CLI to view, search, edit, forget; session-scoped recall; failed runs not saved; secret redaction [CPO]
11b. [ ] Memory hygiene: dedupe and summarize old outcomes, expiry for unverified memories (OWASP ASI06) [CTO]
12. [ ] Tagged release v1.6.0 (CHANGELOG written; GHCR publish workflow ready; tag pending) [COO]
14. [ ] Approval notifications (webhook or push) so a waiting call reaches you away from the UI [CPO]
13. [ ] README landing rewrite and launch [CMO]

## Launch readiness checklist

- [x] LICENSE present (MIT) [GC]
- [x] Repo public [CEO]
- [x] CI green on every PR (required check `test`) [CTO/COO]
- [x] One-command quick start on a clean machine with a free no-key path (`docker compose up --build`, checked in CI) [CPO/COO]
- [x] README as landing page: pitch, real demo, usage, comparison with sources (comparison table added 2026-12-16) [CPO/CMO]
- [x] SECURITY.md, Dependabot, least-privilege CI token, no secrets in repo, known secret leak fixed [CISO]
- [x] Branch protection on main requiring CI status checks only [CISO/COO]
- [ ] CONTRIBUTING.md (done), issue and PR templates (done 2026-12-15), CODE_OF_CONDUCT.md (done 2026-12-16), 3-5 good first issues (drafted 2026-12-17, see meeting) [COO/CMO]
- [ ] Semver tagged release with CHANGELOG.md (CHANGELOG done, version 1.6.0; tags pending) [COO]
- [x] Package or container publishing workflow with steps for Shreyash (`publish-image.yml`; Shreyash pushes tag `v1.6.0`, then sets the GHCR package to public in its settings) [COO]
- [ ] Cost and business model section with measured numbers (per-run token accounting now exists; Groq number not yet measured) [CFO]
- [ ] Repo description, homepage and topics set (description and topics set; no homepage) [CMO]
- [x] LAUNCH.md drafted per social post rules [CMO]
- [ ] Private vulnerability reporting enabled (Shreyash) [CISO]

Launch ready: **no** (9 of 14).

## Open decisions for Shreyash

1. Keep the name "Loop"? It collides with Microsoft Loop in search. Renaming is his call.
2. Enable private vulnerability reporting (Settings, Code security and analysis).
3. Optional: add a `GROQ_API_KEY` repo secret if he wants a real-model smoke test in CI.
4. Run one real task with his Groq key and prices from groq.com/pricing, so `python -m app usage`
   gives the first measured cost figure for LAUNCH.md.
5. Push tag `v1.6.0` and make a GitHub release from CHANGELOG (this also publishes the image to
   ghcr.io via `publish-image.yml`); then set the package's visibility to public in GitHub.
6. Review the 8 Dependabot PRs (#2 to #9); the automated team does not merge PRs it did not open.

## Sources

1. OpenAI Agents SDK, Human-in-the-loop: https://openai.github.io/openai-agents-python/human_in_the_loop
2. Microsoft Agent Framework, Tool approval: https://learn.microsoft.com/en-us/agent-framework/agents/tools/tool-approval
3. CrewAI community, "Human verification before tool execution": https://community.crewai.com/t/human-verification-before-tool-execution/4994
4. pydantic-ai issue 3274, "Human in the Loop Approval for Multi Agent Systems": https://github.com/pydantic/pydantic-ai/issues/3274
5. r/LocalLLaMA rules (third-party mirror, may be outdated): https://r.datuan.dev/r/LocalLLaMA/wiki/index
6. Article on r/opensource rule change for solo and LLM projects (secondary): https://www.promptzone.com/hyun_rao/ropensource-bans-solo-and-llm-projects-what-builders-need-to-know-1ji2
7. LangChain forum, "How are you handling runaway agent costs?" (June 2026): https://forum.langchain.com/t/how-are-you-handling-runaway-agent-costs/3913
8. Cursor forum, "Limit cost per task" (June 2026): https://forum.cursor.com/t/limit-cost-per-task/162936
9. pydantic-ai usage limits: https://pydantic.dev/docs/ai/api/pydantic-ai/usage/
10. Docker Agent budgets: https://docs.docker.com/ai/docker-agent/configuration/budget/
11. smolagents, Secure code execution: https://huggingface.co/docs/smolagents/main/tutorials/secure_code_execution.md
12. OpenHands, Docker sandbox: https://docs.openhands.dev/openhands/usage/sandboxes/docker.md
13. LangChain, Human-in-the-loop: https://docs.langchain.com/oss/python/langchain/human-in-the-loop
14. OpenAI Agents SDK, Human-in-the-loop (always_approve / always_reject): https://openai.github.io/openai-agents-python/human_in_the_loop
15. MCP specification, Tools (2025-11-25), and MCP blog on tool annotations: https://modelcontextprotocol.io/specification/2025-11-25/server/tools.md , https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/
16. OpenAI Agents SDK, MCP: https://openai.github.io/openai-agents-python/mcp
17. LangChain, MCP: https://docs.langchain.com/oss/python/langchain/mcp/index.html
18. pydantic-ai, MCP client: https://ai.pydantic.dev/mcp/client
19. smolagents, tools reference: https://huggingface.co/docs/smolagents/en/reference/tools
20. Jupyter Server, Security: https://jupyter-server.readthedocs.io/en/stable/operators/security.html
21. MLflow, Network security: https://mlflow.org/docs/latest/self-hosting/security/network/
22. MCP specification, Transports (Origin validation, DNS rebinding): https://modelcontextprotocol.io/specification/2025-11-25/basic/transports
23. GHSA-w48q-cv73-mx4w (CVE-2025-66414), MCP TypeScript SDK: https://github.com/modelcontextprotocol/typescript-sdk/security/advisories/GHSA-w48q-cv73-mx4w
24. OWASP Top 10 for Agentic Applications 2026, ASI06 Memory and Context Poisoning: https://genai.owasp.org/agentic-applications-2026/asi06-memory-context-poisoning/
25. mem0, Delete memories: https://docs.mem0.ai/core-concepts/memory-operations/delete
26. Letta ADE, core memory: https://docs.letta.com/guides/ade/core-memory

## Decision Log

- **2026-12-09.** Shreyash approved running this repo with 0 required PR approvals while
  keeping the required CI status check (`test`). Verified on `main`: strict checks, 0 approvals.
- **2026-12-10 04:17 IST.** First leadership meeting. Shipped human-in-the-loop tool approvals
  with a saved, replayable run history, plus a fix for `run_code` leaking server secrets.
  COO (Docker), CISO (container sandbox) and CFO (cost tracking) deferred to next meetings.
  Minutes: [meetings/2026-12-10-0417.md](meetings/2026-12-10-0417.md).
- **2026-12-14 20:10 IST.** Second meeting. Shipped cost control (token accounting, token and
  dollar budgets that stop a run before its next tool call, live meter, Usage tab) bundled with
  a Docker compose quick start checked in CI. CISO's container sandbox is next.
  Minutes: [meetings/2026-12-14-2010.md](meetings/2026-12-14-2010.md).
- **2026-12-15 12:10 IST.** Third meeting. Shipped an isolated sandbox for `run_code` (Docker
  mode, a compose sandbox service with no internet, an API guard against calls from the sandbox,
  and a self check in UI, API and CLI), plus issue and PR templates. CPO's "always allow" is next.
  Minutes: [meetings/2026-12-15-1210.md](meetings/2026-12-15-1210.md).
- **2026-12-16 04:10 IST.** Fourth meeting. Shipped edit-before-approve (schema-checked, model
  is told) and per-session "always allow" rules (revocable; refused for run_code unless the
  sandbox is isolated), plus CODE_OF_CONDUCT.md. CTO's parallel tool calls are next.
  Minutes: [meetings/2026-12-16-0410.md](meetings/2026-12-16-0410.md).
- **2026-12-16 20:10 IST.** Fifth meeting. Shipped MCP tools: a hand-written stdio MCP client,
  servers from `mcp.json`, Tools tab, API and CLI, with every MCP tool asking first unless the
  server is trusted and the tool is read-only. Bundled the README comparison table. CTO's
  parallel calls deferred again with CTO's agreement. Minutes: [meetings/2026-12-16-2010.md](meetings/2026-12-16-2010.md).
- **2026-12-17 12:10 IST.** Sixth meeting. CISO showed a live DNS rebinding request ran code.
  Shipped access control (Host and Origin checks, optional `API_TOKEN` with sign-in, bind
  refusal, anti-framing headers) plus a GHCR image publishing workflow. CTO's parallel calls and
  CPO's memory UI are next. Minutes: [meetings/2026-12-17-1210.md](meetings/2026-12-17-1210.md).
- **2026-12-18 04:10 IST.** Seventh meeting. CISO showed failed runs were saved as memories and
  recalled across sessions. Shipped memory you control (Memory tab, API, CLI, forget from the run
  feed, session-scoped recall, failed runs not saved, secret redaction). CTO agreed after scoped
  recall measured 9.7 ms vs 786 ms; parallel calls is next. Minutes: [meetings/2026-12-18-0410.md](meetings/2026-12-18-0410.md).
