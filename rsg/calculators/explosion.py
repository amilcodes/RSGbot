"""Explosion damage to the player: the cited formula, the Easy rule and exposure.

``explosion.formula`` (evaluated from the fact string): impact = (1 - d / 2P) * exposure;
damage = 7P(impact^2 + impact) + 1 for a player within 2P blocks of the centre (outside
that sphere nothing happens; a fully blocked player inside it still takes 1). Explosions
are scaled by difficulty like mob damage: on Easy ``difficulty.easy_mob_damage_rule``
``min(D, D/2 + 1)``. Plain armor then reduces it (local formula pending a core fact).

Reproduced figures (unarmoured, Easy): bed (power 5) 36.5 / 26.7 / 18.3 at 0 / 2 / 4
blocks and 1 when fully blocked; creeper (power 3) 22.5 / 17.5 at 0 / 1 blocks.
``exposure`` is the fraction of sample rays from the centre to the player that are not
blocked; a correctly placed obsidian shield gives 0.
"""

import math
from typing import Annotated, Literal

from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from .base import FactReader, calculator, survives
from .formula import compile_formula

Difficulty = Literal["easy", "normal"]

SourceArg = Annotated[
    str | None,
    Field(description="Explosion source from the fact base: ghast_fireball, creeper, tnt, bed, respawn_anchor, end_crystal, charged_creeper."),
]
PowerArg = Annotated[float | None, Field(gt=0, le=20, description="Explicit explosion power (instead of a source).")]
ExposureArg = Annotated[float, Field(ge=0.0, le=1.0, description="Unblocked fraction of rays (1 = open, 0 = fully shielded).")]
DifficultyArg = Annotated[Difficulty, Field(description="Game difficulty (ruleset runs are always easy).")]
ArmorArg = Annotated[float, Field(ge=0.0, le=30.0, description="Armor points (full iron = 15).")]
ToughnessArg = Annotated[float, Field(ge=0.0, le=20.0, description="Armor toughness (iron = 0).")]


def explosion_power(r: FactReader, source: str | None, power: float | None) -> float:
    if (source is None) == (power is None):
        raise ValueError("give exactly one of 'source' or 'power'")
    if power is not None:
        return float(power)
    powers = r.mapping("explosion.power")
    if source not in powers:
        raise ValueError(f"unknown explosion source {source!r}; known: {sorted(powers)}")
    return float(powers[source])


def scale_for_difficulty(r: FactReader, damage: float, difficulty: Difficulty) -> float:
    if difficulty == "easy":
        return compile_formula(r.text("difficulty.easy_mob_damage_rule"))(D=damage)
    return damage


def armor_reduced(r: FactReader, damage: float, armor: float, toughness: float) -> float:
    if armor <= 0:
        return damage
    frac = compile_formula(str(r.pending("armor.damage_reduction")))(armor=armor, damage=damage, toughness=toughness)
    return damage * (1.0 - max(0.0, min(1.0, frac)))


def explosion_breakdown(
    r: FactReader,
    power: float,
    distance: float,
    exposure: float = 1.0,
    difficulty: Difficulty = "easy",
    armor: float = 0.0,
    toughness: float = 0.0,
) -> dict[str, float | bool]:
    """Raw, difficulty-scaled and armor-reduced damage of one explosion to the player."""
    if distance < 0:
        raise ValueError("distance must be >= 0")
    if not 0.0 <= exposure <= 1.0:
        raise ValueError("exposure must be in [0, 1]")
    f = compile_formula(r.text("explosion.formula"))
    reach = f.evaluate({"d": distance, "P": power, "exposure": 1.0})["impact"]
    if reach <= 0.0:
        return {"in_range": False, "impact": 0.0, "raw": 0.0, "scaled": 0.0, "damage": 0.0}
    out = f.evaluate({"d": distance, "P": power, "exposure": exposure})
    raw = out["result"]
    scaled = scale_for_difficulty(r, raw, difficulty)
    return {"in_range": True, "impact": out["impact"], "raw": raw, "scaled": scaled, "damage": armor_reduced(r, scaled, armor, toughness)}


def _hp(r: FactReader, hp: float | None) -> float:
    return float(hp) if hp is not None else r.pending_num("player.max_health")


@calculator(
    "explosion_damage",
    "Damage to the player from one explosion (bed, creeper, crystal, ghast fireball, ...) at a distance from its "
    "centre, with exposure, difficulty and armor; says whether it is lethal at the given health.",
)
def explosion_damage(
    facts: FactBase,
    *,
    distance: Annotated[float, Field(ge=0.0, le=64.0, description="Blocks from the explosion centre (bed: the pillow half).")],
    source: SourceArg = None,
    power: PowerArg = None,
    exposure: ExposureArg = 1.0,
    difficulty: DifficultyArg = "easy",
    armor: ArmorArg = 0.0,
    toughness: ToughnessArg = 0.0,
    hp: Annotated[float | None, Field(gt=0.0, le=40.0, description="Current health (default: full).")] = None,
) -> CalcResult:
    r = FactReader(facts)
    p = explosion_power(r, source, power)
    b = explosion_breakdown(r, p, distance, exposure, difficulty, armor, toughness)
    health = _hp(r, hp)
    value = {"source": source, "power": p, "distance": distance, "exposure": exposure, "difficulty": difficulty, **b}
    value["hp"] = health
    value["lethal"] = bool(b["damage"] >= health)
    return r.result(value, "closed_form")


@calculator(
    "explosion_safe_distance",
    "Smallest distance from an explosion centre at which the player keeps at least margin_hp health (survives when 0), "
    "for a source, exposure, difficulty and armor.",
)
def explosion_safe_distance(
    facts: FactBase,
    *,
    source: SourceArg = None,
    power: PowerArg = None,
    exposure: ExposureArg = 1.0,
    difficulty: DifficultyArg = "easy",
    armor: ArmorArg = 0.0,
    toughness: ToughnessArg = 0.0,
    hp: Annotated[float | None, Field(gt=0.0, le=40.0, description="Current health (default: full).")] = None,
    margin_hp: Annotated[
        float, Field(ge=0.0, le=40.0, description="Health that must remain (at least this much; 0 = just survive).")
    ] = 0.0,
) -> CalcResult:
    r = FactReader(facts)
    p = explosion_power(r, source, power)
    health = _hp(r, hp)

    def dmg(d: float) -> float:
        return float(explosion_breakdown(r, p, d, exposure, difficulty, armor, toughness)["damage"])

    if health - margin_hp <= 0:
        raise ValueError("margin_hp leaves no health to spend")
    if survives(dmg(0.0), health, margin_hp):
        safe = 0.0
    else:
        lo, hi = 0.0, 2.0 * p + 1.0  # damage is non-increasing in distance and 0 beyond the blast sphere
        for _ in range(60):
            mid = (lo + hi) / 2.0
            if survives(dmg(mid), health, margin_hp):
                hi = mid
            else:
                lo = mid
        safe = hi
    value = {"source": source, "power": p, "hp": health, "margin_hp": margin_hp, "safe_distance": math.ceil(safe * 100.0 - 1e-9) / 100.0, "damage_at_safe_distance": dmg(safe)}
    return r.result(value, "closed_form", notes="distance rounded up to 0.01 block")


@calculator(
    "explosion_table",
    "Explosion damage to the player at several distances (one row per distance) for planning shields and stances.",
)
def explosion_table(
    facts: FactBase,
    *,
    source: SourceArg = None,
    power: PowerArg = None,
    distances: Annotated[list[float], Field(min_length=1, max_length=64, description="Distances in blocks.")] = [0, 1, 2, 3, 4, 5, 6, 8, 10],  # noqa: B006
    exposure: ExposureArg = 1.0,
    difficulty: DifficultyArg = "easy",
    armor: ArmorArg = 0.0,
    toughness: ToughnessArg = 0.0,
) -> CalcResult:
    r = FactReader(facts)
    p = explosion_power(r, source, power)
    rows = [{"distance": d, **explosion_breakdown(r, p, d, exposure, difficulty, armor, toughness)} for d in distances]
    return r.result({"source": source, "power": p, "rows": rows}, "closed_form")
