"""Ender dragon fight arithmetic: perch odds, strafe odds and perches needed.

* Perch: at the end of each flight path the dragon lands with probability
  ``dragon.perch_probability`` = 1/(3 + c), c = crystals alive (evaluated from the fact
  string). With 0 crystals, P(perch within 6 path ends) = 1 - (2/3)^6 = 91% ("90%").
* Strafe (local formula pending a core fact): after a failed perch roll the dragon strafes
  the player with a probability that falls with distance to the fountain.
* Perches needed: the dragon (``dragon.health``) takes off once the damage taken while
  sitting EXCEEDS ``dragon.sitting_takeoff_damage`` (50); the hit that crosses the threshold
  still lands. Axe only (``axe.stone.damage`` 9 per full-cooldown head hit; the dragon is
  immune to critical hits): 6 hits = 54 per perch -> 4 perches. With a bed: swing while the
  total stays at or under the threshold (5 hits = 45), then detonate the bed under the head
  from behind obsidian. ``dragon.bed_damage_perched`` is UNTESTED and its conservative value
  is 0, so until a validation overlay measures it the calculator plans beds as worthless
  (4 perches) and says so; with a measured 50-60 per bed it gives 2 perches. Crystals alive
  heal the dragon between perches, so the count is only finite with all crystals destroyed.

  Each perch is modelled as a SEQUENCE of damage events that ends with the event taking the
  running total above the threshold (:func:`perch_plan`). A second bed only counts if the
  first left the total at or under the threshold, so with real bed damage at most one bed
  per perch is ever planned (the playbook's one obsidian-shielded bed per perch); asking for
  more beds never yields a one-cycle kill (rejected claim RC-S4, "four beds kill the dragon").
"""

import math
from typing import Annotated

from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from .base import FactReader, calculator
from .formula import compile_formula


def perch_probability(r: FactReader, crystals: int) -> float:
    if crystals < 0:
        raise ValueError("crystals must be >= 0")
    max_c = int(r.mapping("end.pillars")["count"])
    if crystals > max_c:
        raise ValueError(f"there are only {max_c} crystals")
    p = compile_formula(r.text("dragon.perch_probability"))(c=crystals)
    if not 0.0 < p <= 1.0:
        raise ValueError(f"perch probability formula gave {p}")
    return p


@calculator(
    "dragon_perch_odds",
    "Perch odds at each flight-path end from the fact formula {{dragon.perch_probability}} (c = crystals alive): "
    "per-roll probability, P(perch within n path ends), expected path ends and path ends needed for a confidence.",
)
def dragon_perch_odds(
    facts: FactBase,
    *,
    crystals: Annotated[int, Field(ge=0, le=10, description="End crystals still alive.")] = 0,
    path_ends: Annotated[int | None, Field(ge=0, le=1000, description="Path ends to evaluate.")] = 6,
    confidences: Annotated[list[float], Field(description="Confidence levels in (0, 1).")] = [0.5, 0.9, 0.99],  # noqa: B006
) -> CalcResult:
    r = FactReader(facts)
    p = perch_probability(r, crystals)
    value: dict[str, object] = {
        "crystals": crystals,
        "per_roll": p,
        "expected_path_ends": 1.0 / p,
        "path_ends_for_confidence": {
            f"{c:g}": (1 if p >= 1.0 else max(1, math.ceil(math.log(1.0 - c) / math.log(1.0 - p)))) for c in confidences
        },
    }
    if path_ends is not None:
        value["path_ends"] = path_ends
        value["p_perch_within"] = 1.0 - (1.0 - p) ** path_ends
    return r.result(value, "closed_form")


@calculator(
    "dragon_strafe_odds",
    "Probability that the dragon strafes (fires at) the player after a failed perch roll, by player distance to the "
    "fountain and crystals alive.",
)
def dragon_strafe_odds(
    facts: FactBase,
    *,
    distance: Annotated[float, Field(ge=0.0, le=1000.0, description="Player distance to the fountain top block.")],
    crystals: Annotated[int, Field(ge=0, le=10, description="End crystals alive.")] = 0,
) -> CalcResult:
    r = FactReader(facts)
    p_perch = perch_probability(r, crystals)
    p_strafe = compile_formula(str(r.pending("dragon.strafe_probability")))(d=distance, c=crystals)
    value = {
        "distance": distance,
        "crystals": crystals,
        "p_strafe_after_failed_perch": p_strafe,
        "p_perch": p_perch,
        "p_strafe_per_path_end": (1.0 - p_perch) * p_strafe,
    }
    return r.result(value, "closed_form")


def melee_hits_until_takeoff(hit: float, threshold: float) -> int:
    """Hits that land in one perch: the first hit taking the total above ``threshold`` ends it."""
    if hit <= 0:
        raise ValueError("hit damage must be positive")
    return int(math.floor(threshold / hit)) + 1


def perch_plan(hit: float, bed: float, beds: int, threshold: float) -> tuple[float, int, int]:
    """Damage of one perch using at most ``beds`` beds: ``(damage, melee_hits, beds_used)``.

    The perch is a sequence of events; the event that takes the running total ABOVE
    ``threshold`` still lands and ends the perch. Melee first while the total stays at or
    under the threshold, then beds while it is still at or under it, then melee again until
    the crossing hit. Beds that would come after the crossing event are not used.
    """
    if hit <= 0:
        raise ValueError("hit damage must be positive")
    if beds < 0 or bed < 0:
        raise ValueError("beds and bed damage must be >= 0")
    total, melee, used = 0.0, 0, 0
    if beds > 0 and bed > 0:
        while total + hit <= threshold:
            total += hit
            melee += 1
        while used < beds and total <= threshold:
            total += bed
            used += 1
    while total <= threshold:
        total += hit
        melee += 1
    return total, melee, used


@calculator(
    "dragon_perches_needed",
    "Perches needed to kill the dragon by head hits on a sitting dragon (all crystals destroyed), axe only or with "
    "beds. Each perch ends with the event that takes sitting damage past the takeoff threshold, so with real bed "
    "damage only one bed per perch counts. Bed damage comes from the fact base unless given explicitly.",
)
def dragon_perches_needed(
    facts: FactBase,
    *,
    beds_per_perch: Annotated[
        int, Field(ge=0, le=4, description="Beds available per perch (only beds detonated before takeoff are planned).")
    ] = 0,
    hit_damage: Annotated[float | None, Field(gt=0.0, le=100.0, description="Damage per head hit (default: stone axe fact).")] = None,
    bed_damage: Annotated[float | None, Field(ge=0.0, le=100.0, description="Damage per bed to the head (default: fact).")] = None,
    dragon_hp: Annotated[float | None, Field(gt=0.0, le=200.0, description="Dragon health left (default: full).")] = None,
    crystals: Annotated[int, Field(ge=0, le=10, description="Crystals alive (must be 0 for a finite plan).")] = 0,
) -> CalcResult:
    r = FactReader(facts)
    hp = float(dragon_hp) if dragon_hp is not None else r.num("dragon.health")
    threshold = r.num("dragon.sitting_takeoff_damage")
    hit = float(hit_damage) if hit_damage is not None else r.num("axe.stone.damage")
    r.value("dragon.immunities")  # critical hits do not apply: plan full-cooldown non-critical hits
    notes: list[str] = ["the dragon is immune to critical hits; never jump near it"]
    if crystals > 0:
        heal = r.mapping("dragon.crystal_heal")
        value_inf = {
            "perches": None,
            "feasible": False,
            "reason": f"{crystals} crystals alive heal {heal.get('hp_per_half_second')} hp per half second; destroy them first",
        }
        return r.result(value_inf, "closed_form", notes=notes)
    axe_only, axe_hits, _ = perch_plan(hit, 0.0, 0, threshold)
    per_perch = axe_only
    plan = {"melee_hits": axe_hits, "beds": 0}
    if beds_per_perch > 0:
        if bed_damage is None:
            lk = r.lookup("dragon.bed_damage_perched")
            bed = float(lk.value) if isinstance(lk.value, (int, float)) else 0.0
            if lk.used_conservative:
                notes.append("bed damage to a perched dragon is unmeasured; planned with the conservative value")
        else:
            bed = float(bed_damage)
        for b in range(1, beds_per_perch + 1):  # ties keep the plan with fewer beds
            dmg, melee, used = perch_plan(hit, bed, b, threshold)
            if dmg > per_perch + 1e-9:
                per_perch, plan = dmg, {"melee_hits": melee, "beds": used}
        if plan["beds"] < beds_per_perch:
            notes.append(
                f"only {plan['beds']} of {beds_per_perch} beds per perch are planned: the dragon takes off once sitting "
                "damage exceeds the threshold, so later beds would detonate in the air (playbook: one obsidian-shielded "
                "bed per perch)"
            )
    perches = math.ceil(hp / per_perch - 1e-9)
    value = {
        "feasible": True,
        "dragon_hp": hp,
        "takeoff_threshold": threshold,
        "per_perch_damage": per_perch,
        "per_perch_plan": plan,
        "perches": perches,
        "axe_only_perches": math.ceil(hp / axe_only - 1e-9),
    }
    return r.result(value, "closed_form", notes=notes)
