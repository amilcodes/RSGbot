"""Game numbers for the Nether skills, resolved from facts (never literals in code).

:class:`NetherFacts` extends :class:`~rsg.skills.survival.facts.SurvivalFacts` (so the shared
building blocks keep working with it) and looks every id up in the run's
:class:`~rsg.core.knowledge.FactBase` first, then in the motor table, then in this module's
own table ``rsg/skills/nether/data/nether_facts.yaml``. Untested or conflicting facts resolve
to their conservative values (``FactBase.value``): the bastion entity-counter threshold (V09)
stays at its conservative 25 until calibrated, fire resistance does NOT stop blaze fireballs
(V04) and blaze fireballs count 5 HP (V03).

A missing fact raises ``NotConfigured`` (component ``skills_nether.facts``), which
``run_skill_call`` maps to UNAVAILABLE.
"""

from __future__ import annotations

import functools
import math
from pathlib import Path
from typing import Any, Mapping

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.units import TICKS_PER_SECOND, seconds_to_ticks
from rsg.motor.facts import MotorFacts
from rsg.skills.survival.facts import SurvivalFacts

NETHER_FACTS_PATH = Path(__file__).resolve().parent / "data" / "nether_facts.yaml"
COMPONENT = "skills_nether.facts"

# core fact ids (rsg/core/data/facts_core.yaml)
LAVA_SEA_Y = "nether.lava_sea_y"
REGION_SIZE = "nether.region_size"
COUNTER_THRESHOLD = "bastion.entity_counter_threshold"
PIE_SIGNAL = "pie_chart.spawner_signal"
EXAMINE_SECONDS = "barter.examine_seconds"
GOLD_ANGER_RADIUS = "piglin.gold_anger_radius"
GOLD_ARMOUR_NEUTRAL = "piglin.gold_armour_neutral"
BABY_FRACTION = "piglin.baby_fraction"
BLAZE_CYCLE = "blaze.attack_cycle"
BLAZE_HEALTH = "blaze.health"
FIRE_RES_FIREBALL = "fire_resistance.blocks_blaze_fireball"
SPAWNER_RADIUS = "spawner.activation_radius"
SPAWNER_CYCLE = "spawner.cycle"
WITHER_HEIGHT = "wither_skeleton.height"
ENDERMAN_HEIGHT = "enderman.height"
ENDERMAN_PROVOKE = "enderman.provoke_look"
PEARL_DROP = "enderman.pearl_drop_chance"
ROD_DROP = "blaze.rod_drop_chance"
HOGLIN_FUNGUS = "hoglin.avoids_warped_fungus_blocks"
BASTION_TYPES = "bastion.types"
BASTION_GOLD = "bastion.gold_blocks"
PORTAL_LINK = "portal.nether_side_link_radius"
PORTAL_FRAME = "portal.frame"
STONE_AXE_DAMAGE = "axe.stone.damage"
STONE_AXE_COOLDOWN = "axe.stone.cooldown_s"
# knowledge recipe facts (data/facts/recipes.yaml)
RECIPE_INGOTS_FROM_BLOCK = "recipe.gold_ingot_from_gold_block"
RECIPE_INGOT_FROM_NUGGETS = "recipe.gold_ingot_from_nuggets"
RECIPE_BOOTS = "recipe.golden_boots"
# this module's table
SPAWN_VOLUME = "spawner.spawn_volume"
ANGER_SECONDS = "piglin.anger_seconds"
PIGLIN_SIZE = "piglin.size"
BLAZE_SIZE = "blaze.size"
BLAZE_MELEE = "blaze.melee_range_blocks"
ENDERMAN_WIDTH = "enderman.width"
MOB_REACH = "melee.mob_reach_blocks"
NUGGET_DROP = "nether_gold_ore.nugget_drop"
FIRE_RES_SECONDS = "potion.fire_resistance_seconds"
FUNGUS_SOIL = "warped_fungus.plantable_on"
RAMPART_COUNT = "bastion.rampart_count"
ENDERMAN_HEALTH = "enderman.health"

STONE_AXE = "minecraft:stone_axe"
IRON_AXE = "minecraft:iron_axe"


@functools.cache
def load_nether_facts() -> FactBase:
    """The module's own fact table (schema-checked by ``FactBase.load``)."""
    return FactBase.load([NETHER_FACTS_PATH])


class NetherFacts(SurvivalFacts):
    """Typed accessors over the facts the Nether skills need (see the module docstring)."""

    def __init__(self, facts: FactBase | None, motor_facts: MotorFacts | None = None, *, local: FactBase | None = None) -> None:
        super().__init__(facts, motor_facts)
        self.local = local if local is not None else load_nether_facts()
        self._local_used: set[str] = set()

    # -- generic ------------------------------------------------------------------------------------
    def value(self, fact_id: str) -> Any:
        """Run FactBase and motor table first, then this module's table; else ``NotConfigured``."""
        if self.motor.has(fact_id):
            return self.motor.value(fact_id)
        if fact_id in self.local:
            self._local_used.add(fact_id)
            return self.local.value(fact_id).value
        raise NotConfigured(
            COMPONENT,
            f"fact {fact_id} is not in the run's fact base: load the knowledge fact files (<paths.data_dir>/facts)",
            config_key="paths.data_dir",
        )

    def has(self, fact_id: str) -> bool:
        return self.motor.has(fact_id) or fact_id in self.local

    @property
    def used_ids(self) -> set[str]:
        return set(self.motor.used_ids) | set(self._local_used)

    def mapping(self, fact_id: str) -> Mapping[str, Any]:
        v = self.value(fact_id)
        if not isinstance(v, Mapping):
            raise TypeError(f"fact {fact_id} is not a mapping")
        return v

    def field_num(self, fact_id: str, key: str) -> float:
        v = self.mapping(fact_id).get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id}[{key}] is not numeric")
        return float(v)

    # -- terrain and structures -------------------------------------------------------------------
    @property
    def lava_sea_y(self) -> int:
        return int(self.num(LAVA_SEA_Y))

    @property
    def region_size(self) -> int:
        return int(self.num(REGION_SIZE))

    @property
    def counter_threshold(self) -> float:
        """``b - (M + C)`` at or above which a bastion is loaded (V09; conservative 25 until calibrated)."""
        return float(self.num(COUNTER_THRESHOLD))

    @property
    def pie_is_tie_breaker_only(self) -> bool:
        """Until V10 is validated the pie-chart spawner signal only breaks ties."""
        return self.value(PIE_SIGNAL) != "mob_spawner_entry"

    @property
    def bastion_types(self) -> tuple[str, ...]:
        v = self.value(BASTION_TYPES)
        return tuple(str(t) for t in v) if isinstance(v, (list, tuple)) else ()

    @property
    def chalice_gold_blocks(self) -> int:
        return int(self.field_num(BASTION_GOLD, "bridge_chalice"))

    def rampart_count(self, bastion_type: str) -> int | None:
        v = self.mapping(RAMPART_COUNT).get(bastion_type)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    @property
    def portal_link_radius(self) -> float:
        return self.num(PORTAL_LINK)

    @property
    def portal_frame_obsidian(self) -> int:
        return int(self.field_num(PORTAL_FRAME, "obsidian_without_corners"))

    # -- piglins and bartering ----------------------------------------------------------------------
    @property
    def examine_ticks(self) -> int:
        return seconds_to_ticks(self.num(EXAMINE_SECONDS))

    @property
    def gold_anger_radius(self) -> float:
        return self.num(GOLD_ANGER_RADIUS)

    @property
    def gold_armour_neutral(self) -> bool:
        return self.value(GOLD_ARMOUR_NEUTRAL) is True

    @property
    def anger_ticks(self) -> int:
        return seconds_to_ticks(self.num(ANGER_SECONDS))

    @property
    def piglin_height(self) -> float:
        return self.field_num(PIGLIN_SIZE, "height")

    @property
    def ingots_per_block(self) -> int:
        return int(self.field_num(RECIPE_INGOTS_FROM_BLOCK, "count"))

    @property
    def nuggets_per_ingot(self) -> int:
        return _ingredient_count(self.mapping(RECIPE_INGOT_FROM_NUGGETS))

    @property
    def boots_ingots(self) -> int:
        return _ingredient_count(self.mapping(RECIPE_BOOTS))

    @property
    def boots_need_table(self) -> bool:
        grid = self.mapping(RECIPE_BOOTS).get("grid")
        return isinstance(grid, int) and grid > 2

    @property
    def nuggets_need_table(self) -> bool:
        grid = self.mapping(RECIPE_INGOT_FROM_NUGGETS).get("grid")
        return isinstance(grid, int) and grid > 2

    @property
    def nugget_drop(self) -> tuple[int, int]:
        v = self.value(NUGGET_DROP)
        return int(v[0]), int(v[1])

    # -- blazes and the spawner -------------------------------------------------------------------
    @property
    def blaze_charge_ticks(self) -> int:
        return seconds_to_ticks(self.field_num(BLAZE_CYCLE, "charge_s"))

    @property
    def blaze_volley_ticks(self) -> int:
        """Charge plus the fireball spacing of one volley (the time a blaze needs sight for a full volley)."""
        c = self.mapping(BLAZE_CYCLE)
        return seconds_to_ticks(float(c["charge_s"]) + float(c["spacing_s"]) * max(0, int(c["fireballs"]) - 1))

    @property
    def blaze_rest_ticks(self) -> int:
        return seconds_to_ticks(self.field_num(BLAZE_CYCLE, "rest_s"))

    @property
    def blaze_health(self) -> float:
        return self.num(BLAZE_HEALTH)

    @property
    def blaze_melee_range(self) -> float:
        return self.num(BLAZE_MELEE)

    @property
    def blaze_height(self) -> float:
        return self.field_num(BLAZE_SIZE, "height")

    @property
    def blaze_width(self) -> float:
        return self.field_num(BLAZE_SIZE, "width")

    @property
    def fire_res_blocks_fireball(self) -> bool:
        """Conservative False until V04 is validated: fireball impacts still hurt under the potion."""
        return self.value(FIRE_RES_FIREBALL) is True

    @property
    def spawner_activation_radius(self) -> float:
        return self.num(SPAWNER_RADIUS)

    @property
    def spawn_volume(self) -> tuple[float, float]:
        """(horizontal, vertical) half-extents of the spawner's spawn box."""
        return self.field_num(SPAWN_VOLUME, "horizontal"), self.field_num(SPAWN_VOLUME, "vertical")

    @property
    def wither_skeleton_height(self) -> float:
        return self.num(WITHER_HEIGHT)

    @property
    def rod_drop_chance(self) -> float:
        return self.num(ROD_DROP)

    @property
    def fire_res_ticks(self) -> int:
        return seconds_to_ticks(self.num(FIRE_RES_SECONDS))

    def axe_damage(self, axe: str | None) -> float:
        if axe == IRON_AXE and self.has("axe.iron.damage"):
            return self.num("axe.iron.damage")
        return self.num(STONE_AXE_DAMAGE)

    def axe_cooldown_ticks(self, axe: str | None) -> int:
        """Full-charge cooldown of the held axe (a stone axe's when unknown: the longer, safer wait)."""
        s = self.num("axe.iron.cooldown_s") if axe == IRON_AXE and self.has("axe.iron.cooldown_s") else self.num(STONE_AXE_COOLDOWN)
        return int(math.ceil(s * TICKS_PER_SECOND - 1e-9))  # a full charge: round up, never down

    def swings_to_kill(self, health: float, axe: str | None) -> int:
        return max(1, int(math.ceil(health / max(1e-6, self.axe_damage(axe)))))

    # -- endermen and hoglins -----------------------------------------------------------------------
    @property
    def enderman_height(self) -> float:
        return self.num(ENDERMAN_HEIGHT)

    @property
    def enderman_health(self) -> float:
        return self.num(ENDERMAN_HEALTH)

    @property
    def enderman_width(self) -> float:
        return self.num(ENDERMAN_WIDTH)

    @property
    def provoke_ticks(self) -> int:
        return max(1, seconds_to_ticks(self.field_num(ENDERMAN_PROVOKE, "seconds")))

    @property
    def provoke_range(self) -> float:
        return self.field_num(ENDERMAN_PROVOKE, "range_blocks")

    @property
    def pearl_drop_chance(self) -> float:
        return self.num(PEARL_DROP)

    @property
    def mob_reach(self) -> float:
        """Melee reach of a player-width walking mob (conservative 2.0 until validated)."""
        return self.num(MOB_REACH)

    @property
    def hoglin_fungus_radius(self) -> float:
        return self.num(HOGLIN_FUNGUS)

    @property
    def fungus_soil(self) -> tuple[str, ...]:
        v = self.value(FUNGUS_SOIL)
        return tuple(str(b) for b in v) if isinstance(v, (list, tuple)) else ()


def _ingredient_count(recipe: Mapping[str, Any]) -> int:
    """Total ingredient count of an imported recipe fact (``ingredients: [{any_of, count}]``)."""
    total = 0
    for ing in recipe.get("ingredients") or ():
        if isinstance(ing, Mapping):
            total += int(ing.get("count", 1))
    if total <= 0:
        raise TypeError("recipe fact lists no ingredients")
    return total


__all__ = ["COMPONENT", "NETHER_FACTS_PATH", "NetherFacts", "load_nether_facts"]
