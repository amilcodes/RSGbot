"""Fall damage, from the cited formula ``fall.damage_formula`` (``floor(d - 3)``).

The cited formula is what the wiki states; the fact notes say to plan with
``ceil(d - 3)``, which is never lower. The planning bound is obtained by evaluating the
same fact formula with ``floor`` replaced by ``ceil``, so a corrected formula carries over.
Easy does not reduce fall damage (``difficulty.easy_does_not_reduce``) and plain armor does
not either. ``fall.lethal_distance`` (23.5 blocks for a full-health player) is reported
alongside as a cross-check.
"""

import math
from typing import Annotated

from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from .base import FactReader, calculator, survives
from .formula import compile_formula


def fall_damages(r: FactReader, distance: float) -> tuple[float, float]:
    """(cited damage, planning damage) for a fall of ``distance`` blocks; never negative."""
    if distance < 0:
        raise ValueError("fall distance must be >= 0")
    f = compile_formula(r.text("fall.damage_formula"))
    cited = max(0.0, f.evaluate({"d": distance})["result"])
    planning = max(0.0, f.evaluate({"d": distance}, functions={"floor": math.ceil})["result"])
    return cited, max(cited, planning)


def _check_unscaled(r: FactReader) -> None:
    unscaled = r.value("difficulty.easy_does_not_reduce")
    if not isinstance(unscaled, list) or "fall" not in unscaled:
        raise ValueError("fact base no longer says Easy leaves fall damage unscaled; revisit rsg.calculators.fall")


@calculator(
    "fall_damage",
    "Fall damage for a drop of d blocks: the cited fact formula {{fall.damage_formula}} and the planning bound (the "
    "same formula rounding up), not reduced by Easy or plain armor, and whether it is lethal at the given health.",
)
def fall_damage(
    facts: FactBase,
    *,
    distance: Annotated[float, Field(ge=0.0, le=4096.0, description="Fall distance in blocks.")],
    hp: Annotated[float | None, Field(gt=0.0, le=40.0, description="Current health (default: full).")] = None,
) -> CalcResult:
    r = FactReader(facts)
    _check_unscaled(r)
    health = float(hp) if hp is not None else r.pending_num("player.max_health")
    cited, planning = fall_damages(r, distance)
    value = {
        "distance": distance,
        "hp": health,
        "cited_damage": cited,
        "planning_damage": planning,
        "lethal": bool(planning >= health),
        "lethal_cited": bool(cited >= health),
        "cited_lethal_distance_full_health": r.num("fall.lethal_distance"),
    }
    return r.result(value, "closed_form", notes="'lethal' uses the planning bound")


@calculator(
    "max_safe_fall",
    "Largest drop (blocks) survivable at the given health under the planning bound of {{fall.damage_formula}} (rounded "
    "up), keeping at least margin_hp health.",
)
def max_safe_fall(
    facts: FactBase,
    *,
    hp: Annotated[float | None, Field(gt=0.0, le=40.0, description="Current health (default: full).")] = None,
    margin_hp: Annotated[
        float, Field(ge=0.0, le=40.0, description="Health that must remain after landing (at least this much; 0 = just survive).")
    ] = 0.0,
) -> CalcResult:
    r = FactReader(facts)
    _check_unscaled(r)
    health = float(hp) if hp is not None else r.pending_num("player.max_health")
    if health - margin_hp <= 0:
        raise ValueError("margin_hp leaves no health to spend")

    def ok(d: float) -> bool:
        return survives(fall_damages(r, d)[1], health, margin_hp)

    lo, hi = 0.0, 4096.0
    if ok(hi):
        safe = hi
    else:
        for _ in range(80):
            mid = (lo + hi) / 2.0
            if ok(mid):
                lo = mid
            else:
                hi = mid
        safe = lo
    value = {
        "hp": health,
        "margin_hp": margin_hp,
        "max_safe_distance": math.floor(safe * 100.0) / 100.0,
        "cited_lethal_distance_full_health": r.num("fall.lethal_distance"),
    }
    return r.result(value, "closed_form", notes="distance rounded down to 0.01 block; planning bound ceil(d - 3)")
