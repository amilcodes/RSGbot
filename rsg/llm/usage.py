"""Usage and cost accounting into :class:`rsg.core.records.LlmUsage` (one row per provider/model).

``LlmUsage.tokens_in`` is the full input (uncached + cache writes + cache reads),
``cached_tokens`` the cache reads, ``cost_usd`` the priced total.

Tokens and cost are added **per round trip** (:meth:`UsageMeter.add_round`) as each provider
response arrives, and the strategist call is counted separately (:meth:`UsageMeter.count_call`).
So a call that the scheduler times out or cancels after one billed tool round still has that
round's tokens and cost recorded; it is counted in :attr:`UsageMeter.incomplete_calls`
because the usage of its last, unanswered round is unknown (the provider may bill it).

Calls to a model with no known price add tokens but no cost and are counted in
:attr:`UsageMeter.unpriced_calls`; prices that are estimates are counted in
:attr:`UsageMeter.estimated_calls`. Nothing is invented.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from rsg.core.records import LlmUsage

from .base import TokenUsage
from .pricing import ModelPrice, price_for


@dataclass
class _Row:
    calls: int = 0
    usage: TokenUsage = field(default_factory=TokenUsage)
    cost: float = 0.0
    unpriced: int = 0
    estimated: int = 0
    incomplete: int = 0
    rounds: int = 0


class UsageMeter:
    """Accumulates token usage and cost per (provider, model) for the attempt record."""

    def __init__(self, prices: Mapping[str, ModelPrice] | None = None) -> None:
        self._prices = prices
        self._rows: dict[tuple[str, str], _Row] = {}

    def _price(self, provider: str, model: str) -> ModelPrice | None:
        return price_for(model, self._prices, provider=provider)

    def add_round(self, provider: str, model: str, usage: TokenUsage) -> float | None:
        """Record one provider round trip's tokens and cost (no call is counted); returns its cost."""
        row = self._rows.setdefault((provider, model), _Row())
        row.rounds += 1
        row.usage = row.usage + usage
        price = self._price(provider, model)
        if price is None:
            return None
        c = price.cost_usd(usage)
        row.cost += c
        return c

    def count_call(self, provider: str, model: str, *, complete: bool = True, calls: int = 1) -> None:
        """Count strategist call(s) against a row; ``complete=False`` when the last round never returned."""
        row = self._rows.setdefault((provider, model), _Row())
        row.calls += calls
        price = self._price(provider, model)
        if price is None:
            row.unpriced += calls
        elif price.estimate_only:
            row.estimated += calls
        if not complete:
            row.incomplete += calls

    def add(self, provider: str, model: str, usage: TokenUsage, *, calls: int = 1) -> float | None:
        """Record whole call(s) at once (a client that does not report rounds); returns the cost."""
        cost = self.add_round(provider, model, usage)
        self.count_call(provider, model, calls=calls)
        return cost

    @property
    def unpriced_calls(self) -> int:
        return sum(r.unpriced for r in self._rows.values())

    @property
    def estimated_calls(self) -> int:
        return sum(r.estimated for r in self._rows.values())

    @property
    def incomplete_calls(self) -> int:
        """Calls cancelled or timed out before their last round returned (that round's usage is unknown)."""
        return sum(r.incomplete for r in self._rows.values())

    @property
    def total_cost_usd(self) -> float:
        return sum(r.cost for r in self._rows.values())

    @property
    def total_usage(self) -> TokenUsage:
        out = TokenUsage()
        for r in self._rows.values():
            out = out + r.usage
        return out

    def snapshot(self) -> tuple[LlmUsage, ...]:
        """Rows for ``AttemptRecord.llm`` (sorted by provider, model)."""
        return tuple(
            LlmUsage(
                provider=p,
                model=m,
                calls=r.calls,
                tokens_in=r.usage.total_input,
                tokens_out=r.usage.output_tokens,
                cached_tokens=r.usage.cache_read_tokens,
                cost_usd=round(r.cost, 6),
            )
            for (p, m), r in sorted(self._rows.items())
        )


__all__ = ["UsageMeter"]
