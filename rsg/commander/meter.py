"""CommanderMeter: calls, tokens, billed $ and shadow $ (API-price equivalent), latency, budgets.

* **Billed $** uses :mod:`rsg.llm.pricing` (``claude_code`` is the subscription: $0).
* **Shadow $** prices every call at the Anthropic API list prices below, also on claude_code, so
  arms and $ per success are comparable. On claude_code the token counts include the CLI's own
  system prompt, so shadow $ there is an upper bound, flagged ``estimated``.
* Budgets ([R11]): per-role call caps (scaled by the segment's IGT budget) and a shadow-$ cap.
  ``level()`` is the fraction of the $ budget spent (0.7: Opus only for deaths / phase starts;
  1.0: coded for the rest of the attempt).
"""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from rsg.llm.base import TokenUsage
from rsg.llm.pricing import ModelPrice, cost_usd

from .config import CommanderConfig

API_SOURCE = "Anthropic API list prices per MTok (coordinator brief 2026-10-06)"
COMMANDER_PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": ModelPrice(input=4.0, output=20.0, cache_read=0.20, source=API_SOURCE),
    "claude-fable-5-1": ModelPrice(input=10.0, output=50.0, cache_read=0.25, source=API_SOURCE),
    "claude-sonnet-5-5": ModelPrice(input=2.0, output=10.0, cache_read=0.20, source=API_SOURCE),
    "claude-haiku-4-5": ModelPrice(input=1.0, output=5.0, cache_read=0.10, source=API_SOURCE),
}


def budget_role(role: str) -> str:
    """The call-cap key of a role: the Opus critic shares the critic's cap."""
    return "critic" if role == "critic_opus" else role


def image_tokens(width: int, height: int) -> int:
    return int(round(width * height / 750.0))


@dataclass
class _Row:
    role: str
    model: str
    provider: str
    calls: int = 0
    outcomes: Counter[str] = field(default_factory=Counter)
    usage: TokenUsage = field(default_factory=TokenUsage)
    billed_usd: float = 0.0
    shadow_usd: float = 0.0
    latencies: list[float] = field(default_factory=list)
    estimated: bool = False


class CommanderMeter:
    def __init__(self, cfg: CommanderConfig) -> None:
        self.cfg = cfg
        self.rows: dict[tuple[str, str], _Row] = {}
        self.think_wall_s = 0.0
        self.calls_by_role: Counter[str] = Counter()

    def record(self, role: str, provider: str, model: str, usage: TokenUsage | None, latency_s: float, outcome: str, *, price_as: str | None = None) -> float:
        """Account one call; returns its shadow $ (priced as ``price_as``, the role's configured
        model, when the served model id has no API price, e.g. a scripted test double)."""
        r = self.rows.setdefault((role, model), _Row(role, model, provider))
        r.calls += 1
        self.calls_by_role[budget_role(role)] += 1
        r.outcomes[outcome] += 1
        r.latencies.append(float(latency_s))
        shadow = 0.0
        if usage is not None:
            r.usage = r.usage + usage
            p = COMMANDER_PRICES.get(model) or (COMMANDER_PRICES.get(price_as) if price_as else None)
            shadow = p.cost_usd(usage) if p is not None else 0.0
            billed = cost_usd(model, usage, provider=provider)
            r.billed_usd += billed or 0.0
        r.shadow_usd += shadow
        r.estimated = r.estimated or provider == "claude_code"
        return shadow

    def add_think(self, wall_s: float) -> None:
        self.think_wall_s += max(0.0, wall_s)

    @property
    def shadow_usd(self) -> float:
        return sum(r.shadow_usd for r in self.rows.values())

    @property
    def billed_usd(self) -> float:
        return sum(r.billed_usd for r in self.rows.values())

    def level(self) -> float:
        b = self.cfg.budget_usd()
        return 0.0 if b <= 0 else self.shadow_usd / b

    def allow(self, role: str) -> tuple[bool, str]:
        if self.level() >= 1.0:
            return False, f"budget: shadow ${self.shadow_usd:.2f} >= ${self.cfg.budget_usd():.2f}"
        role = budget_role(role)
        cap = self.cfg.max_calls(role)
        if self.calls_by_role[role] >= cap:
            return False, f"call budget: {role} {self.calls_by_role[role]} >= {cap}"
        return True, ""

    def line(self) -> str:
        return f"shadow ${self.shadow_usd:.3f} of ${self.cfg.budget_usd():.2f}; calls " + ", ".join(f"{k} {v}/{self.cfg.max_calls(k)}" for k, v in sorted(self.calls_by_role.items()))

    def summary(self) -> dict[str, Any]:
        by_model: dict[str, Any] = {}
        for (role, model), r in sorted(self.rows.items()):
            lat = sorted(r.latencies)
            by_model[f"{role}:{model}"] = {
                "provider": r.provider,
                "calls": r.calls,
                "outcomes": dict(r.outcomes),
                "tokens_in": r.usage.input_tokens,
                "cache_read": r.usage.cache_read_tokens,
                "cache_write": r.usage.cache_write_tokens,
                "tokens_out": r.usage.output_tokens,
                "usd_billed": round(r.billed_usd, 4),
                "usd_shadow": round(r.shadow_usd, 4),
                "shadow_estimated": r.estimated,
                "latency_p50_s": round(statistics.median(lat), 2) if lat else None,
                "latency_p90_s": round(lat[min(len(lat) - 1, int(0.9 * (len(lat) - 1) + 0.5))], 2) if lat else None,
            }
        return {
            "calls_by_model": by_model,
            "calls_by_role": dict(self.calls_by_role),
            "usd_billed": round(self.billed_usd, 4),
            "usd_shadow": round(self.shadow_usd, 4),
            "think_wall_s": round(self.think_wall_s, 1),
            "budget_usd": round(self.cfg.budget_usd(), 2),
        }


def cost_profile(igt_min: float = 60.0, profile: str = "default") -> dict[str, Any]:
    """docs/COMMANDER.md section 13 as code (``rsg commander cost``): $ per attempt at API prices."""
    per_call = {
        "commander": (6800, 2042, 700, "claude-sonnet-5-5"),
        "escalation": (6800, 2500, 2000, "claude-fable-5-1"),
        "glance": (0, 1350, 60, "claude-haiku-4-5"),
        "critic_sonnet": (3000, 2242, 400, "claude-sonnet-5-5"),
        "critic_opus": (3000, 2242, 1200, "claude-fable-5-1"),
        "spotter": (1236, 3241, 383, "claude-sonnet-5-5"),
    }
    counts = {
        "lean": {"commander": 45, "escalation": 8, "glance": 150, "critic_sonnet": 12, "critic_opus": 3, "spotter": 30},
        "default": {"commander": 70, "escalation": 18, "glance": 90, "critic_sonnet": 18, "critic_opus": 7, "spotter": 40},
        "heavy": {"commander": 0, "escalation": 90, "glance": 900, "critic_sonnet": 0, "critic_opus": 25, "spotter": 40},
    }[profile]
    scale = igt_min / 60.0
    rows = {}
    total = 0.0
    for k, n in counts.items():
        cached, unc, out, model = per_call[k]
        p = COMMANDER_PRICES[model]
        c = p.cost_usd(TokenUsage(input_tokens=unc, output_tokens=out, cache_read_tokens=cached))
        rows[k] = {"calls": round(n * scale), "usd_per_call": round(c, 4), "usd": round(c * n * scale, 3)}
        total += c * n * scale
    return {"profile": profile, "igt_min": igt_min, "rows": rows, "usd_per_attempt": round(total, 2), "note": "cache writes (~$0.25 per attempt) not included; claude_code bills $0 within plan limits"}


__all__ = ["COMMANDER_PRICES", "CommanderMeter", "budget_role", "cost_profile", "image_tokens"]
