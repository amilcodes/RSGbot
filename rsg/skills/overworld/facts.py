"""Game numbers the Overworld and portal skills use, read from facts (never literals).

:class:`FieldFacts` resolves every id through the run's :class:`~rsg.core.knowledge.FactBase`
first (core facts, the knowledge module's ``data/facts/`` and validation overlays), then the
motor table (player geometry, speeds, reach), then this module's own table
``data/field_facts.yaml`` (water flow interval and range, the treasure-map scale, the golem's
height). Untested or conflicting facts resolve to their conservative values, which is what
makes the golem pillar 4 blocks until V13 is validated and the cast time box 180 s until V01.

A missing fact is an unconfigured fact base: :class:`~rsg.core.errors.NotConfigured`
(component ``skills_overworld.facts``), which ``run_skill_call`` maps to UNAVAILABLE.
"""

from __future__ import annotations

import fnmatch
import functools
from pathlib import Path
from typing import Any, Mapping

from rsg.core.errors import FactNotFound, NotConfigured
from rsg.core.knowledge import FactBase, FactLookup
from rsg.core.version import TICKS_PER_SECOND
from rsg.motor.facts import MotorFacts

FIELD_FACTS_PATH = Path(__file__).resolve().parent / "data" / "field_facts.yaml"
COMPONENT = "skills_overworld.facts"

# fact ids (core unless noted)
IRON_Y_RANGE = "ore.iron_y_range"
CAVE_LAVA_Y_RANGE = "caves.lava_flood_y_range"
GOLEM_SAFE_HEIGHT = "golem.safe_pillar_height"
GOLEM_CANNOT_ATTACK_ABOVE = "golem.cannot_attack_above"
GOLEM_HEALTH = "golem.health"
GOLEM_IRON = "golem.iron_drop_range"
GOLEM_HEIGHT = "golem.height"  # module table
GOLEM_WIDTH = "golem.width"  # module table
AXE_DAMAGE = "axe.stone.damage"
AXE_COOLDOWN = "axe.stone.cooldown_s"
TREASURE_OFFSET = "buried_treasure.chunk_offset"
CHUNK_LINE = "f3.chunk_line_in_chunk_position"
MAP_SCALE = "map.treasure_blocks_per_pixel"  # module table
KIT_IRON = "kit.iron_ingots"
FOOD_HOUR = "food.hour_budget_points"
FLINT_CHANCE = "gravel.flint_chance"
SMELT_SECONDS = "smelting.seconds_per_item"
LOOT_IRON_7 = "loot.iron_7plus"
LOOT_RUINED = "loot.ruined_portal"
PORTAL_FRAME = "portal.frame"
FLUID_MIXING = "fluid.mixing"
CAST_ORDER = "portal.bucket_cast_order"
MIN_INTERIOR = "portal.min_interior"  # module table
WATER_INTERVAL = "fluid.water_flow_interval_ticks"  # module table
WATER_RANGE = "fluid.water_flow_range_blocks"  # module table
LAVA_RANGE = "fluid.lava_flow_range_overworld_blocks"  # module table
ENDERMAN_HEIGHT = "enderman.height"
PEARL_CHANCE = "enderman.pearl_drop_chance"
FIRST_SPAWN = "daycycle.first_outdoor_spawn_tick"
SPAWN_END = "daycycle.monster_spawn_end_tick"  # module table
PREFERRED_TOOL = "block.preferred_tool"  # module table
TOOL_DURABILITY = "tool.durability"  # module table
BED_TAG = "tag.items.beds"


@functools.cache
def load_field_facts() -> FactBase:
    """The module's own fact table (schema-checked by ``FactBase.load``)."""
    return FactBase.load([FIELD_FACTS_PATH])


class FieldFacts:
    """Typed accessors: run FactBase, then the motor table, then the module table."""

    def __init__(self, facts: FactBase | None, motor_facts: MotorFacts | None = None, *, local: FactBase | None = None) -> None:
        self.facts = facts
        self.motor = motor_facts or MotorFacts(facts)
        self.local = local if local is not None else load_field_facts()
        self.used_ids: set[str] = set()

    # -- generic -------------------------------------------------------------------------------------------------
    def lookup(self, fact_id: str) -> FactLookup:
        try:
            r = self.motor.lookup(fact_id)
        except FactNotFound:
            if fact_id not in self.local:
                raise NotConfigured(
                    COMPONENT,
                    f"fact {fact_id} is not in the run's fact base: load the knowledge fact files (<paths.data_dir>/facts)",
                    config_key="paths.data_dir",
                ) from None
            r = self.local.value(fact_id)
        self.used_ids.add(fact_id)
        return r

    def value(self, fact_id: str) -> Any:
        return self.lookup(fact_id).value

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id} is not numeric")
        return float(v)

    def pair(self, fact_id: str) -> tuple[float, float]:
        v = self.value(fact_id)
        if not isinstance(v, (list, tuple)) or len(v) != 2:
            raise TypeError(f"fact {fact_id} is not a pair")
        return float(v[0]), float(v[1])

    def mapping(self, fact_id: str) -> Mapping[str, Any]:
        v = self.value(fact_id)
        if not isinstance(v, Mapping):
            raise TypeError(f"fact {fact_id} is not a mapping")
        return v

    def has(self, fact_id: str) -> bool:
        return self.motor.has(fact_id) or fact_id in self.local

    def used_conservative(self, fact_id: str) -> bool:
        return bool(self.lookup(fact_id).used_conservative)

    # -- ores, caves, lava ----------------------------------------------------------------------------------------
    @property
    def iron_y_max(self) -> int:
        """Highest feet level at which iron ore generates (63 in 1.16.1; never on mountain faces)."""
        return int(self.pair(IRON_Y_RANGE)[1])

    @property
    def cave_lava_y_max(self) -> int:
        """Caves are flooded with lava up to this level (10 in 1.16.1)."""
        return int(self.pair(CAVE_LAVA_Y_RANGE)[1])

    @property
    def flint_chance(self) -> float:
        return self.num(FLINT_CHANCE)

    @property
    def smelt_ticks(self) -> int:
        return int(round(self.num(SMELT_SECONDS) * TICKS_PER_SECOND))

    # -- golem and weapons ---------------------------------------------------------------------------------------
    @property
    def golem_safe_height(self) -> int:
        """Pillar height for a golem fight (conservative 4 until V13 is validated)."""
        return int(self.num(GOLEM_SAFE_HEIGHT))

    @property
    def golem_cannot_attack_above(self) -> float:
        return self.num(GOLEM_CANNOT_ATTACK_ABOVE)

    @property
    def golem_health(self) -> float:
        return self.num(GOLEM_HEALTH)

    @property
    def golem_iron(self) -> tuple[int, int]:
        lo, hi = self.pair(GOLEM_IRON)
        return int(lo), int(hi)

    @property
    def golem_height(self) -> float:
        return self.num(GOLEM_HEIGHT)

    @property
    def golem_width(self) -> float:
        return self.num(GOLEM_WIDTH)

    @property
    def axe_damage(self) -> float:
        return self.num(AXE_DAMAGE)

    @property
    def axe_cooldown_ticks(self) -> int:
        return int(round(self.num(AXE_COOLDOWN) * TICKS_PER_SECOND))

    # -- treasure -----------------------------------------------------------------------------------------------
    @property
    def treasure_offset(self) -> tuple[int, int]:
        x, z = self.pair(TREASURE_OFFSET)
        return int(x), int(z)

    @property
    def chunk_line_in_chunk(self) -> bool:
        """The F3 Chunk line shows the in-chunk position (true in 1.16.1)."""
        return self.value(CHUNK_LINE) is True

    @property
    def treasure_map_blocks_per_pixel(self) -> float:
        return self.num(MAP_SCALE)

    # -- kit and food ---------------------------------------------------------------------------------------------
    @property
    def kit_iron(self) -> int:
        return int(self.num(KIT_IRON))

    @property
    def food_hour_points(self) -> float:
        return self.num(FOOD_HOUR)

    def iron_7plus(self, source: str) -> float | None:
        v = self.mapping(LOOT_IRON_7).get(source)
        return None if v is None else float(v)

    def ruined_portal_odds(self) -> Mapping[str, Any]:
        return self.mapping(LOOT_RUINED)

    # -- portal -----------------------------------------------------------------------------------------------------
    @property
    def frame_obsidian(self) -> int:
        """Obsidian in a frame without corners (10)."""
        return int(self.mapping(PORTAL_FRAME)["obsidian_without_corners"])

    @property
    def portal_interior(self) -> tuple[int, int]:
        """Smallest portal interior (width, height): (2, 3)."""
        w, h = self.pair(MIN_INTERIOR)
        return int(w), int(h)

    @property
    def fire_last(self) -> bool:
        return self.mapping(PORTAL_FRAME).get("fire_last") is not False

    @property
    def cast_time_box_ticks(self) -> int:
        """The cast's time box: the conservative ``time_box_s`` until V01 is validated, else the
        upper end of the measured range."""
        v = self.mapping(CAST_ORDER)
        if "time_box_s" in v:
            s = float(v["time_box_s"])
        else:
            s = float(max(v.get("seconds", [120])))
        return int(round(s * TICKS_PER_SECOND))

    @property
    def recast_on_cobble(self) -> bool:
        """Mine and recast a cobblestone or stone result (the conservative policy)."""
        return self.mapping(CAST_ORDER).get("mine_and_recast_on_cobble_or_stone", True) is not False

    @property
    def water_flow_interval_ticks(self) -> int:
        return int(self.num(WATER_INTERVAL))

    @property
    def water_flow_range(self) -> int:
        return int(self.num(WATER_RANGE))

    @property
    def lava_flow_range(self) -> int:
        return int(self.num(LAVA_RANGE))

    # -- endermen -----------------------------------------------------------------------------------------------------
    @property
    def enderman_height(self) -> float:
        return self.num(ENDERMAN_HEIGHT)

    @property
    def pearl_chance(self) -> float:
        return self.num(PEARL_CHANCE)

    @property
    def night_start_tick(self) -> int:
        return int(self.num(FIRST_SPAWN))

    @property
    def night_end_tick(self) -> int:
        return int(self.num(SPAWN_END))

    # -- items --------------------------------------------------------------------------------------------------------
    @property
    def bed_ids(self) -> tuple[str, ...]:
        """Every bed colour (fact tag.items.beds): villages generate beds in many colours."""
        v = self.value(BED_TAG)
        if not isinstance(v, (list, tuple)) or not v:
            raise TypeError(f"fact {BED_TAG} is not a list of item ids")
        return tuple(str(i) for i in v)

    # -- tools --------------------------------------------------------------------------------------------------------
    def tool_kind(self, block_id: str | None) -> str | None:
        """``pickaxe`` / ``axe`` / ``shovel`` / ``hoe`` for a block id (None: no tool helps)."""
        if block_id is None:
            return None
        for kind, patterns in self.mapping(PREFERRED_TOOL).items():
            if any(fnmatch.fnmatchcase(block_id, p) for p in patterns):
                return str(kind)
        return None

    def tool_durability(self, item: str) -> int | None:
        """Uses ``item`` survives (fact ``tool.durability`` by tier: ``minecraft:stone_pickaxe`` -> stone), None
        for an item of no listed tier."""
        tier = item.split(":", 1)[-1].split("_", 1)[0]
        v = self.mapping(TOOL_DURABILITY).get(tier)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    # -- player -----------------------------------------------------------------------------------------------------
    @property
    def block_reach(self) -> float:
        return self.motor.block_reach

    @property
    def entity_reach(self) -> float:
        return self.motor.entity_reach

    def eye_height(self, sneaking: bool = False) -> float:
        return self.motor.eye_height_for(sneaking)

    def speed_bps(self, gait: str = "walk") -> float:
        return self.motor.speed_bps(gait)


__all__ = ["FIELD_FACTS_PATH", "FieldFacts", "load_field_facts"]
