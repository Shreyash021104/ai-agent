"""Postgres-backed long-term memory + run log.

Memories are stored with their embedding as a float array; retrieval ranks by
cosine similarity. At this scale a Python-side cosine over the candidate set is
plenty; production would use pgvector's `<=>` operator + an HNSW index, which is a
drop-in change (store the embedding in a `vector` column, rank in SQL)."""
from __future__ import annotations

import json
from typing import Optional

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .embed import cosine, embed

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS memories (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session    text,
  kind       text NOT NULL DEFAULT 'fact',   -- fact | task_outcome | preference
  text       text NOT NULL,
  embedding  jsonb NOT NULL,
  metadata   jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS runs (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session    text,
  task       text NOT NULL,
  status     text NOT NULL DEFAULT 'running', -- running | done | halted | over_budget | abandoned
  iterations int NOT NULL DEFAULT 0,
  trace      jsonb NOT NULL DEFAULT '[]',
  answer     text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS runs_created_at_idx ON runs (created_at DESC);

-- Token and cost accounting (added in 1.1.0). ADD COLUMN IF NOT EXISTS keeps
-- this safe to re-run on a database created by an older version.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS input_tokens    int NOT NULL DEFAULT 0;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS output_tokens   int NOT NULL DEFAULT 0;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS cost_usd        numeric(12, 6);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS usage_estimated boolean NOT NULL DEFAULT false;

-- "Always allow this tool in this session" (added in 1.3.0). One row per
-- (session, tool); deleting the row revokes it.
CREATE TABLE IF NOT EXISTS approval_rules (
  session        text NOT NULL,
  tool           text NOT NULL,
  created_by_run uuid,
  created_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (session, tool)
);
"""


class Store:
    def __init__(self, database_url: str):
        conninfo = database_url.replace("postgres://", "postgresql://", 1)
        self.pool = ConnectionPool(conninfo, min_size=1, max_size=8, open=True,
                                   kwargs={"row_factory": dict_row})

    def close(self) -> None:
        self.pool.close()

    def migrate(self) -> None:
        with self.pool.connection() as conn:
            conn.execute(SCHEMA)

    # ── Memory ─────────────────────────────────────────────────────────────
    def remember(self, text: str, *, kind: str = "fact", session: str | None = None,
                 metadata: dict | None = None) -> dict:
        with self.pool.connection() as conn:
            return conn.execute(
                """INSERT INTO memories (session, kind, text, embedding, metadata)
                   VALUES (%s,%s,%s,%s::jsonb,%s::jsonb) RETURNING *""",
                (session, kind, text, json.dumps(embed(text)), json.dumps(metadata or {})),
            ).fetchone()

    def recall(self, query: str, top_k: int = 3, min_score: float = 0.15) -> list[dict]:
        """Return the top_k most similar memories to `query` (cosine), above a
        floor so irrelevant memories aren't surfaced."""
        q = embed(query)
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT id, kind, text, embedding, created_at FROM memories").fetchall()
        scored = []
        for r in rows:
            score = cosine(q, r["embedding"])
            if score >= min_score:
                scored.append((score, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for score, r in scored[:top_k]:
            out.append({"id": str(r["id"]), "kind": r["kind"], "text": r["text"],
                        "score": round(score, 3), "created_at": r["created_at"].isoformat()})
        return out

    # ── Run log ────────────────────────────────────────────────────────────
    def start_run(self, task: str, session: str | None) -> str:
        with self.pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO runs (session, task) VALUES (%s,%s) RETURNING id",
                (session, task)).fetchone()
            return str(row["id"])

    def finish_run(self, run_id: str, *, status: str, iterations: int, trace: list, answer: str,
                   usage: dict | None = None) -> None:
        u = usage or {}
        with self.pool.connection() as conn:
            conn.execute(
                """UPDATE runs SET status=%s, iterations=%s, trace=%s::jsonb, answer=%s,
                       input_tokens=%s, output_tokens=%s, cost_usd=%s, usage_estimated=%s
                   WHERE id=%s""",
                (status, iterations, json.dumps(trace), answer,
                 int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                 u.get("cost_usd"), bool(u.get("estimated")), run_id))

    def get_run(self, run_id: str) -> Optional[dict]:
        with self.pool.connection() as conn:
            return conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()

    def list_runs(self, limit: int = 20, session: str | None = None) -> list[dict]:
        """Most recent runs first, without the (possibly large) trace."""
        limit = max(1, min(int(limit), 100))
        q = ("SELECT id, session, task, status, iterations, answer, created_at, "
             "input_tokens, output_tokens, input_tokens + output_tokens AS total_tokens, "
             "cost_usd::float AS cost_usd, usage_estimated, "
             "(SELECT count(*) FROM jsonb_array_elements(trace) e "
             " WHERE e->>'type' = 'approval') AS approvals "
             "FROM runs {where} ORDER BY created_at DESC LIMIT %s")
        with self.pool.connection() as conn:
            if session:
                return conn.execute(q.format(where="WHERE session=%s"), (session, limit)).fetchall()
            return conn.execute(q.format(where=""), (limit,)).fetchall()

    # ── Approval rules ("always allow this tool in this session") ──────────
    def add_rule(self, session: str, tool: str, run_id: str | None = None) -> dict:
        with self.pool.connection() as conn:
            return conn.execute(
                """INSERT INTO approval_rules (session, tool, created_by_run) VALUES (%s,%s,%s)
                   ON CONFLICT (session, tool) DO UPDATE SET created_at = approval_rules.created_at
                   RETURNING session, tool, created_by_run, created_at""",
                (session, tool, run_id)).fetchone()

    def is_always_allowed(self, session: str, tool: str) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("SELECT 1 FROM approval_rules WHERE session=%s AND tool=%s",
                                (session, tool)).fetchone() is not None

    def list_rules(self, session: str | None = None) -> list[dict]:
        q = "SELECT session, tool, created_by_run, created_at FROM approval_rules {w} ORDER BY created_at"
        with self.pool.connection() as conn:
            if session is not None:
                return conn.execute(q.format(w="WHERE session=%s"), (session,)).fetchall()
            return conn.execute(q.format(w="")).fetchall()

    def delete_rule(self, session: str, tool: str) -> bool:
        with self.pool.connection() as conn:
            cur = conn.execute("DELETE FROM approval_rules WHERE session=%s AND tool=%s",
                               (session, tool))
            return cur.rowcount > 0

    def usage_summary(self, days: int = 30, session: str | None = None) -> dict:
        """Totals over the last `days` days: what the agent has cost you.
        cost_usd only adds up runs that had prices set; `unpriced_runs` says
        how many runs are missing from that dollar figure."""
        days = max(1, min(int(days), 3650))
        where = "WHERE created_at >= now() - make_interval(days => %s)"
        params: list = [days]
        if session:
            where += " AND session = %s"
            params.append(session)
        with self.pool.connection() as conn:
            tot = conn.execute(
                f"""SELECT count(*) AS runs,
                           coalesce(sum(input_tokens), 0)::bigint  AS input_tokens,
                           coalesce(sum(output_tokens), 0)::bigint AS output_tokens,
                           sum(cost_usd)::float AS cost_usd,
                           count(*) FILTER (WHERE cost_usd IS NULL) AS unpriced_runs,
                           count(*) FILTER (WHERE status = 'over_budget') AS over_budget_runs,
                           bool_or(usage_estimated) AS estimated
                    FROM runs {where}""", params).fetchone()
            by_day = conn.execute(
                f"""SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day,
                           count(*) AS runs,
                           coalesce(sum(input_tokens + output_tokens), 0)::bigint AS tokens,
                           sum(cost_usd)::float AS cost_usd
                    FROM runs {where} GROUP BY 1 ORDER BY 1""", params).fetchall()
            top = conn.execute(
                f"""SELECT id, task, status, input_tokens + output_tokens AS total_tokens,
                           cost_usd::float AS cost_usd, created_at
                    FROM runs {where}
                    ORDER BY input_tokens + output_tokens DESC, created_at DESC LIMIT 5""",
                params).fetchall()
        runs = int(tot["runs"])
        tokens = int(tot["input_tokens"]) + int(tot["output_tokens"])
        return {"days": days, "runs": runs,
                "input_tokens": int(tot["input_tokens"]), "output_tokens": int(tot["output_tokens"]),
                "total_tokens": tokens,
                "avg_tokens_per_run": round(tokens / runs) if runs else 0,
                "cost_usd": None if tot["cost_usd"] is None else round(tot["cost_usd"], 6),
                "unpriced_runs": int(tot["unpriced_runs"]),
                "over_budget_runs": int(tot["over_budget_runs"]),
                "estimated": bool(tot["estimated"]),
                "by_day": by_day, "top_runs": top}
