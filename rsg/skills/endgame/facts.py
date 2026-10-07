"""Game numbers for the endgame skills, resolved from facts (never literals in code).

:class:`EndgameFacts` looks every id up in the run's :class:`~rsg.core.knowledge.FactBase`
first, then in the motor table (player geometry, reach, the breath-cloud radius), then in
this module's own table ``rsg/skills/endgame/data/endgame_facts.yaml`` (projectile
ballistics, the bow charge curve, the crystal hitbox, the frame count, the exit portal and
the sitting dragon's scan box). Untested or conflicting facts resolve to their conservative
values (``FactBase.value``). A missing fact raises ``NotConfigured`` (component
``skills_endgame.facts``), which ``run_skill_call`` maps to UNAVAILABLE.

Formula strings (the bow power curve, the dragon perch probability) are evaluated by the
calculators' safe evaluator (:func:`rsg.calculators.evaluate_formula`).
"""

from __future__ import annotations

import functools
import math
from pathlib import Path
from typing import Any

from rsg.core.errors import FactNotFound, NotConfigured
from rsg.core.knowledge import FactBase, FactLookup
from rsg.core.units import Vec3
from rsg.core.version import TICKS_PER_SECOND
from rsg.motor.facts import MotorFacts

ENDGAME_FACTS_PATH = Path(__file__).resolve().parent / "data" / "endgame_facts.yaml"
COMPONENT = "skills_endgame.facts"


@functools.cache
def load_endgame_facts() -> FactBase:
    """The module's own fact table (schema-checked by ``FactBase.load``)."""
    return FactBase.load([ENDGAME_FACTS_PATH])


class EndgameFacts:
    """Typed accessors over the facts the endgame skills need."""

    def __init__(self, facts: FactBase | None, motor_facts: MotorFacts | None = None, *, local: FactBase | None = None) -> None:
        self.facts = facts
        self.motor = motor_facts or MotorFacts(facts)
        self.local = local if local is not None else load_endgame_facts()
        self.used_ids: set[str] = set()

    # -- generic ------------------------------------------------------------------------------------
    def lookup(self, fact_id: str) -> FactLookup:
        """Run FactBase, then the motor table, then this module's table."""
        if self.facts is not None and fact_id in self.facts:
            self.used_ids.add(fact_id)
            return self.facts.value(fact_id)
        if self.motor.has(fact_id):
            self.used_ids.add(fact_id)
            return self.motor.lookup(fact_id)
        if fact_id in self.local:
            self.used_ids.add(fact_id)
            return self.local.value(fact_id)
        raise NotConfigured(
            COMPONENT,
            f"fact {fact_id} is not in the run's fact base: load the knowledge fact files (<paths.data_dir>/facts)",
            config_key="paths.data_dir",
        )

    def value(self, fact_id: str) -> Any:
        return self.lookup(fact_id).value

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id} is not numeric")
        return float(v)

    def mapping(self, fact_id: str) -> dict[str, Any]:
        v = self.value(fact_id)
        if not isinstance(v, dict):
            raise TypeError(f"fact {fact_id} is not a mapping")
        return dict(v)

    def has(self, fact_id: str) -> bool:
        try:
            self.lookup(fact_id)
        except NotConfigured:
            return False
        return True

    def used_conservative(self, fact_id: str) -> bool:
        return self.lookup(fact_id).used_conservative

    # -- eyes and strongholds -----------------------------------------------------------------------
    @property
    def eye_target_offset(self) -> tuple[int, int]:
        """Chunk-relative x/z an eye flies toward (8, 8 in 1.16.1; fact ``eye.target_chunk_offset``)."""
        v = self.value("eye.target_chunk_offset")
        return int(v[0]), int(v[1])

    @property
    def sink_distance(self) -> float:
        """Horizontal distance to the target below which a thrown eye sinks."""
        return self.num("eye.sink_distance_blocks")

    @property
    def eye_flight_distance(self) -> float:
        """Horizontal flight of a thrown eye before it hovers (where a dropped eye lies)."""
        return self.num("eye.flight_distance_blocks")

    @property
    def shatter_chance(self) -> float:
        return self.num("eye.shatter_chance")

    @property
    def dig_offset(self) -> tuple[int, int]:
        """Chunk-relative dig spot beside the starter staircase (3, 3)."""
        v = self.mapping("stronghold.staircase_chunk_offset")
        return int(v["dig_at"][0]), int(v["dig_at"][1])

    @property
    def staircase_offset(self) -> tuple[int, int]:
        v = self.mapping("stronghold.staircase_chunk_offset")
        return int(v["staircase"][0]), int(v["staircase"][1])

    @property
    def portal_room_never_within(self) -> int:
        """The portal room is never within this many rooms of the start."""
        return int(self.mapping("stronghold.portal_room_distance")["never_within"])

    @property
    def frame_count(self) -> int:
        return int(self.num("end_portal.frame_count"))

    @property
    def eyes_per_rod(self) -> int:
        """Blaze powder per rod (one powder per eye)."""
        if self.has("recipe.blaze_powder"):
            v = self.value("recipe.blaze_powder")
            if isinstance(v, dict) and isinstance(v.get("count"), int):
                return int(v["count"])
        from rsg.calculators.pending import PENDING_FACTS

        return int(PENDING_FACTS["recipe.blaze_powder_per_rod"].value)

    # -- the End -------------------------------------------------------------------------------------
    @property
    def platform_center(self) -> Vec3:
        """Feet position on arrival (100, 49, 0)."""
        c = self.mapping("end.platform")["center"]
        return Vec3(float(c[0]), float(c[1]), float(c[2]))

    @property
    def platform_facing(self) -> str:
        return str(self.mapping("end.platform").get("facing", "west"))

    @property
    def platform_half_width(self) -> float:
        """Blocks from the arrival platform's centre column to its edge column (5x5: 2)."""
        return self.num("end.platform_half_width_blocks")

    @property
    def ring_radius(self) -> float:
        return float(self.mapping("end.pillars")["ring_radius"])

    @property
    def pillar_count(self) -> int:
        return int(self.mapping("end.pillars")["count"])

    @property
    def caged_tops(self) -> tuple[int, ...]:
        return tuple(int(v) for v in self.mapping("end.pillars")["caged_tops_y"])

    @property
    def pillar_top_max(self) -> int:
        """The tallest spike's top block y (fact ``end.pillar_top_y``)."""
        return int(self.mapping("end.pillar_top_y")["max"])

    @property
    def pillar_centres(self) -> list[tuple[float, float]]:
        """The ten spike centre columns (fact ``end.pillar_centres``)."""
        return [(float(c[0]), float(c[1])) for c in self.value("end.pillar_centres")]

    @property
    def exit_center_xz(self) -> tuple[float, float]:
        c = self.mapping("end.exit_portal")["center_xz"]
        return float(c[0]), float(c[1])

    @property
    def exit_bowl_radius(self) -> float:
        return float(self.mapping("end.exit_portal")["bowl_radius"])

    @property
    def crystal_size(self) -> tuple[float, float]:
        v = self.mapping("end_crystal.hitbox")
        return float(v["width"]), float(v["height"])

    @property
    def crystal_explosion_power(self) -> float:
        return float(self.mapping("explosion.power")["end_crystal"])

    @property
    def bed_explosion_power(self) -> float:
        return float(self.mapping("explosion.power")["bed"])

    @property
    def crystal_heal_range(self) -> float:
        return float(self.mapping("dragon.crystal_heal")["range_blocks"])

    # -- the player ----------------------------------------------------------------------------------
    @property
    def max_health(self) -> float:
        """Full health (fact ``player.max_health``)."""
        return self.num("player.max_health")

    @property
    def eye_height(self) -> float:
        """Standing eye height (motor fact ``player.eye_height``)."""
        return float(self.motor.eye_height)

    # -- the dragon ----------------------------------------------------------------------------------
    @property
    def dragon_health(self) -> float:
        return self.num("dragon.health")

    @property
    def takeoff_damage(self) -> float:
        """A sitting dragon takes off after more than this much damage in one perch."""
        return self.num("dragon.sitting_takeoff_damage")

    @property
    def death_animation_ticks(self) -> int:
        return int(self.num("dragon.death_animation_ticks"))

    @property
    def scan_box(self) -> tuple[float, float]:
        v = self.mapping("dragon.sitting_scan_box")
        return float(v["horizontal"]), float(v["vertical"])

    @property
    def crits_immune(self) -> bool:
        v = self.value("dragon.immunities")
        return bool(isinstance(v, dict) and v.get("critical_hits"))

    @property
    def arrows_immune_perched(self) -> bool:
        v = self.value("dragon.immunities")
        return bool(isinstance(v, dict) and v.get("arrows_while_perched"))

    def perch_probability(self, crystals: int) -> float:
        """``dragon.perch_probability`` (1/(3 + c)) evaluated for ``crystals`` alive."""
        from rsg.calculators import evaluate_formula

        return float(evaluate_formula(str(self.value("dragon.perch_probability")), c=float(crystals)))

    def breath_radius(self) -> float:
        """Radius of the perched dragon's flame cloud (conservative while untested)."""
        v = self.value("dragon.breath_cloud_radius")
        if isinstance(v, dict):
            return float(v.get("perch_flame", max(float(x) for x in v.values())))
        return float(v)

    def fireball_cloud_radius(self) -> float:
        v = self.value("dragon.breath_cloud_radius")
        if isinstance(v, dict):
            return float(v.get("fireball_max", max(float(x) for x in v.values())))
        return float(v)

    @property
    def bed_shield_block(self) -> str:
        return str(self.value("bed.blast_shield_block"))

    @property
    def bed_damage_perched(self) -> float:
        """Bed damage to a perched dragon (conservative 0 until V06 measures it)."""
        v = self.value("dragon.bed_damage_perched")
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0

    # -- weapons and projectiles ---------------------------------------------------------------------
    @property
    def axe_damage(self) -> float:
        return self.num("axe.stone.damage")

    @property
    def axe_cooldown_s(self) -> float:
        return self.num("axe.stone.cooldown_s")

    @property
    def axe_cooldown_ticks(self) -> float:
        """The stone axe's attack cooldown in game ticks (fact seconds times the core tick rate)."""
        return self.axe_cooldown_s * TICKS_PER_SECOND

    @property
    def silverfish_health(self) -> float:
        return self.num("silverfish.health")

    @property
    def entity_reach(self) -> float:
        return float(self.motor.num("player.entity_reach"))

    @property
    def block_reach(self) -> float:
        return float(self.motor.block_reach)

    def arrow(self) -> tuple[float, float, float]:
        """(gravity, drag, full-charge launch speed) per tick."""
        v = self.mapping("projectile.arrow")
        return float(v["gravity"]), float(v["drag"]), float(v["full_charge_speed"])

    def snowball(self) -> tuple[float, float, float]:
        v = self.mapping("projectile.snowball")
        return float(v["gravity"]), float(v["drag"]), float(v["speed"])

    @property
    def bow_full_charge_ticks(self) -> int:
        return int(self.num("bow.full_charge_ticks"))

    def bow_power(self, ticks: int) -> float:
        from rsg.calculators import evaluate_formula

        return max(0.0, min(1.0, float(evaluate_formula(str(self.value("bow.power_formula")), t=float(ticks)))))

    def fall_damage(self, distance: float) -> float:
        """Planning fall damage (the calculators' conservative of the cited and ceil formulas)."""
        if distance <= 0:
            return 0.0
        from rsg.calculators.base import FactReader
        from rsg.calculators.fall import fall_damages

        if self.facts is None:
            raise NotConfigured(COMPONENT, "fall damage needs the run's fact base", config_key="paths.data_dir")
        try:
            _, planning = fall_damages(FactReader(self.facts), float(distance))
        except FactNotFound as exc:  # pragma: no cover - core facts always carry the formula
            raise NotConfigured(COMPONENT, str(exc), config_key="paths.data_dir") from exc
        return float(planning)

    def explosion_safe_distance(self, power: float, *, hp: float | None = None, margin_hp: float = 0.0, exposure: float = 1.0) -> float:
        """Distance (blocks) from an explosion of ``power`` that leaves ``margin_hp`` (calculator)."""
        from rsg.calculators import explosion_safe_distance

        if self.facts is None:
            raise NotConfigured(COMPONENT, "explosion distances need the run's fact base", config_key="paths.data_dir")
        res = explosion_safe_distance(self.facts, power=power, hp=hp, margin_hp=margin_hp, exposure=exposure)
        v = res.value
        d = v.get("safe_distance") if isinstance(v, dict) else v
        if not isinstance(d, (int, float)) or not math.isfinite(float(d)):
            raise NotConfigured(COMPONENT, "explosion_safe_distance returned no distance", config_key="paths.data_dir")
        return float(d)


__all__ = ["COMPONENT", "ENDGAME_FACTS_PATH", "EndgameFacts", "load_endgame_facts"]
