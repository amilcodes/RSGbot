"""Kills needed for mob drops (endermen -> pearls, blazes -> rods), closed form.

Each player kill drops the item independently with the fact-base chance
(``enderman.pearl_drop_chance``, ``blaze.rod_drop_chance``; no Looting in this route), so
the number of drops in n kills is Binomial(n, p). Reproduced report figures: 24 expected
kills for 12 pearls, 32 kills give 94.5% for 12 and 36 kills give 93% for 14; 14 expected
kills for 7 rods and 20 kills give 94%.
"""

import math
from typing import Annotated, Literal

from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from .base import FactReader, calculator

DROP_FACTS: dict[str, str] = {
    "enderman": "enderman.pearl_drop_chance",
    "blaze": "blaze.rod_drop_chance",
}
"""Mob -> fact id of the per-kill drop chance."""

Mob = Literal["enderman", "blaze"]


def binomial_pmf(n: int, i: int, p: float) -> float:
    """P(Binomial(n, p) == i), computed in log space (safe for large n)."""
    if i < 0 or i > n:
        return 0.0
    if p <= 0.0:
        return 1.0 if i == 0 else 0.0
    if p >= 1.0:
        return 1.0 if i == n else 0.0
    log = math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(p) + (n - i) * math.log1p(-p)
    return math.exp(log)


def binomial_tail(n: int, k: int, p: float) -> float:
    """P(Binomial(n, p) >= k)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if k > n / 2:
        return min(1.0, sum(binomial_pmf(n, i, p) for i in range(k, n + 1)))
    return max(0.0, 1.0 - sum(binomial_pmf(n, i, p) for i in range(0, k)))


def kills_for_confidence(target: int, p: float, confidence: float, *, limit: int = 100_000) -> int:
    """Smallest n with P(Binomial(n, p) >= target) >= confidence."""
    if not 0.0 < p <= 1.0:
        raise ValueError("drop chance must be in (0, 1]")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be in (0, 1)")
    n = max(target, int(target / p) - 1)
    while binomial_tail(n, target, p) >= confidence and n > target:
        n -= 1
    while binomial_tail(n, target, p) < confidence:
        n += 1
        if n > limit:
            raise ValueError("confidence unreachable within the kill limit")
    return n


@calculator(
    "kills_for_drops",
    "Kills needed for a drop target: endermen -> ender pearls, blazes -> blaze rods (player kills, no Looting). "
    "Returns expected kills, kills for each requested confidence and, if 'kills' is given, P(target within that many kills).",
)
def kills_for_drops(
    facts: FactBase,
    *,
    mob: Annotated[Mob, Field(description="'enderman' (ender pearls) or 'blaze' (blaze rods).")],
    target: Annotated[int, Field(ge=1, le=256, description="Drops needed.")],
    kills: Annotated[int | None, Field(ge=0, le=100_000, description="Kills available/planned.")] = None,
    confidences: Annotated[list[float], Field(description="Confidence levels in (0, 1).")] = [0.9, 0.95, 0.99],  # noqa: B006
) -> CalcResult:
    r = FactReader(facts)
    p = r.num(DROP_FACTS[mob])
    notes = []
    if mob == "blaze":
        r.value("blaze.rods_require_player_or_wolf_kill")
        notes.append("rods drop only from player (or wolf) kills")
    value: dict[str, object] = {
        "mob": mob,
        "target": target,
        "drop_chance": p,
        "expected_kills": target / p,
        "kills_for_confidence": {f"{c:g}": kills_for_confidence(target, p, c) for c in confidences},
    }
    if kills is not None:
        value["kills"] = kills
        value["probability"] = binomial_tail(kills, target, p)
        value["expected_drops"] = kills * p
    return r.result(value, "closed_form", notes=notes)
