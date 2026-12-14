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
| OpenAI Agents SDK | `needs_approval` on tools; the run pauses with interruptions you approve or reject, then resume from a serialized RunState [1] | Loop is a single small loop you can read and modify; approvals stream live to a built-in UI; works keyless |
| Microsoft Agent Framework | Tool approval: the run returns a request instead of an answer, the caller passes the decision back in a new run [2] | Same idea, no framework to learn; decision happens inside the same streaming run |
| LangGraph / LangChain | Interrupts for human-in-the-loop with checkpointing (docs page could not be fetched this meeting; not verified in detail) | Loop has no graph abstraction and no checkpointer; easier to read, less durable across restarts |
| pydantic-ai | `UsageLimits` caps requests, tokens and cost per run and raises `UsageLimitExceeded` [9] | Loop shows the meter live in a UI, keeps per-run usage in history, and stops before proposed tools run |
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

## Status table (updated 2026-12-14 20:10 IST)

| Seat | Status | Top risk |
|---|---|---|
| CEO | Cost control + Docker quick start shipped | Differentiation vs pydantic-ai / OpenAI Agents SDK |
| CPO | Meter, per-run budgets and Usage tab in the UI | Approvals still ask every time (no "always allow") |
| CTO | 48 tests pass; usage parsed from Groq responses | Mock token counts are estimates; approvals single-process |
| CISO | Image runs non-root, port bound to 127.0.0.1 | `run_code` still not in its own container; API has no auth |
| COO | `docker compose up` works with no key; CI job proves it | No tagged release yet |
| CMO | Two real screenshots of cost control in README | Name "Loop" collides with Microsoft Loop |
| CFO | Tokens and cost recorded per run | No measured Groq cost yet (needs a real key run) |
| GC | Base images permissive (PSF Python, PostgreSQL License) | Name not trademark-checked |

## Roadmap (prioritized)

1. [x] Human-in-the-loop approvals for side-effecting tools, with UI, CLI and API [CPO]
2. [x] Saved run history with trace replay [CTO]
3. [x] Docker compose one-command quick start (app + Postgres), no key needed [COO]
4. [x] Per-run token and cost accounting with token/dollar budgets, live meter, Usage tab [CFO]
4b. [ ] First measured Groq cost number (needs Shreyash's key) [CFO]
5. [ ] Container sandbox for `run_code` (no network, read-only FS) [CISO]
6. [ ] "Always allow this tool for this session" option and editable arguments before approval [CPO]
7. [ ] Parallel tool calls when the model proposes several [CTO]
8. [ ] Optional API token auth so the server can safely bind beyond localhost [CISO]
9. [ ] Pluggable tools from a folder or MCP servers [CPO]
10. [ ] Neural embedder option + pgvector HNSW for memory [CTO]
11. [ ] Memory management UI: view, search and delete memories [CPO]
12. [ ] Tagged v1.1.0 release (CHANGELOG written; tag pending) [COO]
13. [ ] README landing rewrite and launch [CMO]

## Launch readiness checklist

- [x] LICENSE present (MIT) [GC]
- [x] Repo public [CEO]
- [x] CI green on every PR (required check `test`) [CTO/COO]
- [x] One-command quick start on a clean machine with a free no-key path (`docker compose up --build`, checked in CI) [CPO/COO]
- [ ] README as landing page: pitch, real demo, usage, comparison with sources (demo and usage done; comparison table not yet in README) [CPO/CMO]
- [x] SECURITY.md, Dependabot, least-privilege CI token, no secrets in repo, known secret leak fixed [CISO]
- [x] Branch protection on main requiring CI status checks only [CISO/COO]
- [ ] CONTRIBUTING.md (done), CODE_OF_CONDUCT.md, issue and PR templates, 3-5 good first issues [COO/CMO]
- [ ] Semver tagged release with CHANGELOG.md (CHANGELOG done, version 1.1.0; tag pending) [COO]
- [ ] Package or container publishing workflow with steps for Shreyash [COO]
- [ ] Cost and business model section with measured numbers (per-run token accounting now exists; Groq number not yet measured) [CFO]
- [ ] Repo description, homepage and topics set (description and topics set; no homepage) [CMO]
- [x] LAUNCH.md drafted per social post rules [CMO]
- [ ] Private vulnerability reporting enabled (Shreyash) [CISO]

Launch ready: **no** (7 of 14).

## Open decisions for Shreyash

1. Keep the name "Loop"? It collides with Microsoft Loop in search. Renaming is his call.
2. Enable private vulnerability reporting (Settings, Code security and analysis).
3. Optional: add a `GROQ_API_KEY` repo secret if he wants a real-model smoke test in CI.
4. Run one real task with his Groq key and prices from groq.com/pricing, so `python -m app usage`
   gives the first measured cost figure for LAUNCH.md.
5. Tag v1.1.0 as a GitHub release (CHANGELOG is ready).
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
