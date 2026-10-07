"""List prices for the strategist models (USD per million tokens) and per-call cost.

These are provider prices, not game numbers. They change; :data:`PRICES` is a snapshot
with its source, and a deployment can pass its own table to :class:`~rsg.llm.usage.UsageMeter`.

* ``claude-opus-5-5``: $4 input / $20 output, cache reads $0.20; cache writes at 1.25x input
  with the 5-minute TTL and 2x input with the 1-hour TTL (Anthropic model table and prompt
  caching reference, cached 2026-09-25).
* ``claude-fable-5-1``: $10 / $50, cache reads $0.25, writes at 1.25x input.
* GPT-6 Astra: $10 / $50 list (Vals AI, 4 Sept 2026, as quoted in the design report). The
  cache-read rate is unpublished here, so cached tokens are priced at the full input rate
  (an upper bound) and the cost is flagged as an estimate.

* Calls through the ``claude_code`` provider run on the user's Claude subscription (Claude Code
  login): there is no per-token charge, so they are priced at :data:`SUBSCRIPTION_PRICE` ($0)
  whatever the model. Their tokens are still metered (plan limits are token-based).

A model missing from the table has no cost (``None``): the usage meter counts the call as
unpriced instead of inventing a number.
"""

from __future__ import annotations

from typing import Mapping

from pydantic import BaseModel, ConfigDict, Field

from .base import TokenUsage

CACHE_WRITE_MULTIPLIER_5M = 1.25
CACHE_WRITE_MULTIPLIER_1H = 2.0


class ModelPrice(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: float = Field(ge=0)  # USD per million uncached input tokens
    output: float = Field(ge=0)
    cache_read: float | None = Field(default=None, ge=0)  # None: unpublished (priced at the input rate)
    cache_write: float | None = Field(default=None, ge=0)  # 5-minute TTL; None: input x CACHE_WRITE_MULTIPLIER_5M
    cache_write_1h: float | None = Field(default=None, ge=0)  # 1-hour TTL; None: input x CACHE_WRITE_MULTIPLIER_1H
    source: str = ""

    @property
    def estimate_only(self) -> bool:
        return self.cache_read is None

    def cost_usd(self, usage: TokenUsage) -> float:
        read = self.cache_read if self.cache_read is not None else self.input
        write_5m = self.cache_write if self.cache_write is not None else self.input * CACHE_WRITE_MULTIPLIER_5M
        write_1h = self.cache_write_1h if self.cache_write_1h is not None else self.input * CACHE_WRITE_MULTIPLIER_1H
        w1h = min(usage.cache_write_1h_tokens, usage.cache_write_tokens)
        total = (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * read
            + (usage.cache_write_tokens - w1h) * write_5m
            + w1h * write_1h
        )
        return total / 1_000_000.0


ANTHROPIC_SOURCE = "Anthropic model and pricing table (claude-api reference, cached 2026-09-25)"

PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": ModelPrice(input=4.0, output=20.0, cache_read=0.20, source=ANTHROPIC_SOURCE),
    "claude-fable-5-1": ModelPrice(input=10.0, output=50.0, cache_read=0.25, source=ANTHROPIC_SOURCE),
    "claude-opus-5": ModelPrice(input=5.0, output=25.0, cache_read=0.50, source=ANTHROPIC_SOURCE),
    "claude-opus-4-8": ModelPrice(input=5.0, output=25.0, cache_read=0.50, source=ANTHROPIC_SOURCE),
    "claude-sonnet-5-5": ModelPrice(input=2.0, output=10.0, cache_read=0.20, source=ANTHROPIC_SOURCE),
    "claude-haiku-4-5": ModelPrice(input=1.0, output=5.0, cache_read=0.10, source=ANTHROPIC_SOURCE),
}
"""Known prices by exact model id. Astra's id is configured by the user; see :func:`price_for`."""

SUBSCRIPTION_PROVIDERS = frozenset({"claude_code"})
SUBSCRIPTION_PRICE = ModelPrice(
    input=0.0,
    output=0.0,
    cache_read=0.0,
    cache_write=0.0,
    cache_write_1h=0.0,
    source="Claude subscription via the Claude Code login: no per-token charge (plan usage limits apply)",
)

ASTRA_LIST_PRICE = ModelPrice(input=10.0, output=50.0, cache_read=None, source="Vals AI on X, 4 Sept 2026 (design report)")


def price_for(model: str, table: Mapping[str, ModelPrice] | None = None, *, provider: str | None = None) -> ModelPrice | None:
    """Price of ``model``: :data:`SUBSCRIPTION_PRICE` for a subscription provider (``claude_code``),
    else the exact id in ``table`` (default :data:`PRICES`), else Astra's list price for an OpenAI
    model whose id names Astra, else ``None``."""
    if provider in SUBSCRIPTION_PROVIDERS:
        return SUBSCRIPTION_PRICE
    t = PRICES if table is None else table
    if model in t:
        return t[model]
    if provider == "openai" and "astra" in model.lower():
        return ASTRA_LIST_PRICE
    return None


def cost_usd(model: str, usage: TokenUsage, table: Mapping[str, ModelPrice] | None = None, *, provider: str | None = None) -> float | None:
    p = price_for(model, table, provider=provider)
    return None if p is None else p.cost_usd(usage)


__all__ = [
    "ASTRA_LIST_PRICE",
    "CACHE_WRITE_MULTIPLIER_1H",
    "CACHE_WRITE_MULTIPLIER_5M",
    "PRICES",
    "SUBSCRIPTION_PRICE",
    "SUBSCRIPTION_PROVIDERS",
    "ModelPrice",
    "cost_usd",
    "price_for",
]
