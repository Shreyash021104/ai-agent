# Changelog

All notable changes to this project are written down here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
