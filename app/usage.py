"""Token and cost accounting for a run, plus the budget guardrail.

Every model reply carries a `Usage` (input and output tokens). The agent adds
them up in a `RunUsage`, turns tokens into dollars with the prices you set, and
checks the run's `Budget` after every model reply. If the run has gone over its
token or dollar cap, it stops before running any more tools.

Two honest limits, stated up front:
  * Real numbers come from the provider (Groq returns `usage` on every reply).
    The keyless mock model has no tokenizer, so it reports an ESTIMATE
    (about 4 characters per token) and every total built from it is flagged
    `estimated: true` so the UI and CLI can say so.
  * Prices change, so none are hard-coded. Set PRICE_INPUT_PER_MTOK and
    PRICE_OUTPUT_PER_MTOK (US dollars per million tokens) from your provider's
    pricing page. With no prices set, cost is reported as unknown (null),
    never as a made-up number, and a dollar cap cannot be enforced.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

from .config import cfg


@dataclass
class Usage:
    """Tokens used by ONE model reply."""
    input_tokens: int = 0
    output_tokens: int = 0
    estimated: bool = False   # True when counted by a heuristic, not by the provider

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


def estimate_tokens(obj) -> int:
    """Rough token count for text or JSON-able data: ~4 characters per token.
    Only used when the model does not report usage (the keyless mock)."""
    text = obj if isinstance(obj, str) else json.dumps(obj, default=str)
    return max(1, (len(text) + 3) // 4)


@dataclass(frozen=True)
class Prices:
    """US dollars per million tokens. None means "not configured"."""
    input_per_mtok: Optional[float] = None
    output_per_mtok: Optional[float] = None

    @property
    def known(self) -> bool:
        return self.input_per_mtok is not None and self.output_per_mtok is not None

    def cost(self, input_tokens: int, output_tokens: int) -> Optional[float]:
        if not self.known:
            return None
        return (input_tokens * self.input_per_mtok + output_tokens * self.output_per_mtok) / 1_000_000

    @classmethod
    def from_config(cls) -> "Prices":
        return cls(_opt_float(cfg.price_input_per_mtok), _opt_float(cfg.price_output_per_mtok))


@dataclass(frozen=True)
class Budget:
    """Per-run caps. None (or 0) means no cap on that dimension."""
    max_tokens: Optional[int] = None
    max_cost_usd: Optional[float] = None

    @classmethod
    def resolve(cls, max_tokens: Optional[int] = None,
                max_cost_usd: Optional[float] = None) -> "Budget":
        """Per-run values win; anything left as None falls back to the server
        settings MAX_TOKENS_PER_RUN / MAX_COST_PER_RUN_USD. 0 turns a cap off."""
        t = cfg.max_tokens_per_run if max_tokens is None else max_tokens
        c = _opt_float(cfg.max_cost_per_run_usd) if max_cost_usd is None else max_cost_usd
        return cls(int(t) if t and int(t) > 0 else None,
                   float(c) if c is not None and float(c) > 0 else None)

    def as_dict(self) -> dict:
        return {"max_tokens": self.max_tokens, "max_cost_usd": self.max_cost_usd}


@dataclass
class RunUsage:
    """Running totals for one agent run."""
    prices: Prices = field(default_factory=Prices)
    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0
    estimated: bool = False

    def add(self, u: Optional[Usage]) -> None:
        self.model_calls += 1
        if u is None:
            return
        self.input_tokens += max(0, int(u.input_tokens))
        self.output_tokens += max(0, int(u.output_tokens))
        self.estimated = self.estimated or u.estimated

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def cost_usd(self) -> Optional[float]:
        return self.prices.cost(self.input_tokens, self.output_tokens)

    def over(self, budget: Budget) -> Optional[str]:
        """A human-readable reason if the run is over budget, else None."""
        if budget.max_tokens is not None and self.total_tokens > budget.max_tokens:
            return (f"used {self.total_tokens:,} tokens, over the {budget.max_tokens:,}-token "
                    f"budget for this run")
        cost = self.cost_usd
        if budget.max_cost_usd is not None and cost is not None and cost > budget.max_cost_usd:
            return f"spent ${cost:.4f}, over the ${budget.max_cost_usd:.4f} budget for this run"
        return None

    def as_dict(self) -> dict:
        cost = self.cost_usd
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "total_tokens": self.total_tokens, "model_calls": self.model_calls,
                "cost_usd": None if cost is None else round(cost, 6),
                "estimated": self.estimated}


def _opt_float(v) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    v = str(v).strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        raise ValueError(f"expected a number, got {v!r}") from None
