"""Typed value schemas and id conventions for the knowledge module's fact families.

Every number the goal graph, the food table and retrieval use lives in a
:class:`rsg.core.knowledge.Fact` whose ``value`` is a plain dict/list. This module
defines the shape of those values (validated on read, so a malformed fact file fails
loudly instead of producing a wrong plan) and the id helpers, so the offline importers
(writers) and the run-time readers agree on one format.

Fact families and their writers (``data/facts/<file>.yaml``):

    =====================  ======================  =============================================
    id prefix              file                    writer
    =====================  ======================  =============================================
    ``recipe.<stem>``      recipes.yaml            importers.jar / importers.mcmeta (derived)
    ``tag.items.<name>``   tags.yaml               importers.jar / importers.mcmeta (resolved)
    ``loot.summary.<p>``   loot_summary.yaml       importers.jar / importers.mcmeta (derived)
    ``food.item.<name>``   foods.yaml              importers.minecraft_data (seeded from research)
    ``item.<name>``        items.yaml              importers.minecraft_data
    ``block.<name>``       blocks.yaml             importers.minecraft_data
    ``entity.<name>``      entities.yaml           importers.minecraft_data
    ``food.effect.<n>``    food_effects.yaml       curated from research notes (cited/untested)
    ``food.safe_items``    food_safety.yaml        curated allowlist (foods fail closed without it)
    ``food.reserved_items`` food_safety.yaml       curated (emergency heals: golden apples)
    ``player.max_*``       player.yaml             curated from research notes (cited)
    ``acquire.<name>``     acquisition.yaml        curated from research notes (cited/untested)
    ``fuel.<name>``        acquisition.yaml        curated from research notes (cited/untested)
    =====================  ======================  =============================================

Recipes store only derived ingredient counts (never the raw data-pack JSON), as
docs/LICENSING.md requires for Mojang data.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MC_NAMESPACE = "minecraft"
TAG_PREFIX = "#"  # ingredient alternatives that reference an item tag: "#minecraft:planks"
GATE_TAG_PREFIX = "tag:"  # exit-gate notation in phases.yaml: "tag:beds"

_FACT_SEGMENT_RE = re.compile(r"[^a-z0-9_]+")


def ns(item: str) -> str:
    """Namespaced item id (``bucket`` -> ``minecraft:bucket``); tag refs keep their ``#``."""
    if item.startswith(TAG_PREFIX):
        body = item[1:]
        return TAG_PREFIX + (body if ":" in body else f"{MC_NAMESPACE}:{body}")
    return item if ":" in item else f"{MC_NAMESPACE}:{item}"


def bare(item: str) -> str:
    """Item id without namespace or tag marker (``#minecraft:planks`` -> ``planks``)."""
    s = item[1:] if item.startswith(TAG_PREFIX) else item
    return s.split(":", 1)[1] if ":" in s else s


def fact_segment(name: str) -> str:
    """Lower-snake fact-id segment from an arbitrary resource path segment."""
    seg = _FACT_SEGMENT_RE.sub("_", name.lower()).strip("_")
    if not seg:
        raise ValueError(f"cannot build a fact-id segment from {name!r}")
    return seg


def recipe_fact_id(stem: str) -> str:
    return f"recipe.{fact_segment(stem)}"


def tag_fact_id(tag: str) -> str:
    """``minecraft:planks`` / ``#minecraft:planks`` / ``planks`` -> ``tag.items.planks``."""
    return f"tag.items.{fact_segment(bare(tag))}"


def food_fact_id(item: str) -> str:
    return f"food.item.{fact_segment(bare(item))}"


def food_effect_fact_id(item: str) -> str:
    return f"food.effect.{fact_segment(bare(item))}"


def acquire_fact_id(item: str) -> str:
    return f"acquire.{fact_segment(bare(item))}"


def item_fact_id(item: str) -> str:
    return f"item.{fact_segment(bare(item))}"


def block_fact_id(block: str) -> str:
    return f"block.{fact_segment(bare(block))}"


def entity_fact_id(entity: str) -> str:
    return f"entity.{fact_segment(bare(entity))}"


def loot_fact_id(table_path: str) -> str:
    """``chests/buried_treasure`` -> ``loot.summary.chests.buried_treasure``."""
    parts = [fact_segment(p) for p in table_path.strip("/").split("/") if p]
    return "loot.summary." + ".".join(parts)


def gate_tag_to_item_tag(gate_item: str) -> str | None:
    """``tag:beds`` -> ``minecraft:beds``; plain item ids -> None."""
    if not gate_item.startswith(GATE_TAG_PREFIX):
        return None
    return ns(gate_item[len(GATE_TAG_PREFIX) :])


# --- recipes ---------------------------------------------------------------------------------------------------------

RecipeKind = Literal["crafting_shaped", "crafting_shapeless", "smelting"]


class Ingredient(BaseModel):
    """One ingredient slot group: ``count`` units of any one of ``any_of`` (items or ``#tags``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    any_of: tuple[str, ...] = Field(min_length=1)
    count: int = Field(default=1, ge=1)

    @field_validator("any_of")
    @classmethod
    def _namespaced(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(ns(x) for x in v)


class RecipeUnlock(BaseModel):
    """When the recipe appears in the recipe book (1.16.1 recipe advancements).

    ``items_any_of`` holds item ids and ``#tag`` refs whose pickup unlocks it; ``other``
    lists non-inventory triggers (``minecraft:enter_block minecraft:water`` for boats).
    An empty unlock means no advancement was found (manual placement only).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    items_any_of: tuple[str, ...] = ()
    other: tuple[str, ...] = ()


class RecipeValue(BaseModel):
    """Derived form of one data-pack recipe (counts only, no pattern)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: RecipeKind
    result: str
    count: int = Field(default=1, ge=1)
    ingredients: tuple[Ingredient, ...] = Field(min_length=1)
    grid: Literal[2, 3] | None = None  # minimal crafting grid; None for smelting
    cooking_ticks: int | None = None
    group: str | None = None
    unlock: RecipeUnlock = Field(default_factory=RecipeUnlock)

    @field_validator("result")
    @classmethod
    def _ns_result(cls, v: str) -> str:
        return ns(v)

    @model_validator(mode="after")
    def _station_fields(self) -> "RecipeValue":
        if self.kind == "smelting":
            if self.grid is not None or self.cooking_ticks is None:
                raise ValueError("a smelting recipe has cooking_ticks and no grid")
            if len(self.ingredients) != 1 or self.ingredients[0].count != 1:
                raise ValueError("a smelting recipe has exactly one single ingredient")
        elif self.grid is None:
            raise ValueError("a crafting recipe declares its minimal grid (2 or 3)")
        return self

    @property
    def station(self) -> str:
        """``inventory`` (2x2 grid), ``crafting_table`` (3x3) or ``furnace``."""
        if self.kind == "smelting":
            return "furnace"
        return "inventory" if self.grid == 2 else "crafting_table"


# --- foods ------------------------------------------------------------------------------------------------------------


class FoodValue(BaseModel):
    """Hunger points and saturation restored by eating one item."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hunger: int = Field(ge=0, le=20)
    saturation: float = Field(ge=0.0)

    @property
    def food_points(self) -> float:
        """Hunger + saturation: the unit of the overworld exit gate's ``food_points_min``."""
        return self.hunger + self.saturation


class FoodEffectValue(BaseModel):
    """A harmful side effect of eating (rotten flesh, raw chicken ...)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    effect: str
    chance: float = Field(gt=0.0, le=1.0)
    seconds: float | None = None
    never_eat: bool = False  # refused even on the allow_risky path (chorus fruit: random teleport)


# --- acquisition (gather rules) --------------------------------------------------------------------------------------

AcquireMethod = Literal["mine", "chop", "kill", "barter", "loot", "fill", "harvest"]


class AcquisitionValue(BaseModel):
    """How a raw material enters the inventory when it is not crafted.

    * ``tool_any_of``: any one of these must be held (tiers listed cheapest first, so a
      planner builds the first). Empty = bare hand works.
    * ``yield_range`` / ``yield_fact`` / ``chance_fact``: expected units per source.
      ``yield_fact`` names a ``[min, max]`` fact that overrides ``yield_range``;
      ``chance_fact`` names a fact holding a per-source probability (``gravel.flint_chance``).
    * Several ways to get one item: the primary rule is ``acquire.<item>``, alternatives
      are ``acquire.<item>.<variant>`` (``acquire.ender_pearl.barter``).
    * ``consumes``: items used up by the acquisition (filling a bucket consumes it).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: AcquireMethod
    source: str
    tool_any_of: tuple[str, ...] = ()
    yield_range: tuple[float, float] = (1.0, 1.0)
    yield_fact: str | None = None
    chance_fact: str | None = None
    consumes: dict[str, int] = Field(default_factory=dict)
    dimension: str | None = None  # overworld / the_nether / the_end, when only one applies

    @field_validator("tool_any_of")
    @classmethod
    def _ns_tools(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(ns(x) for x in v)

    @field_validator("consumes")
    @classmethod
    def _ns_consumes(cls, v: dict[str, int]) -> dict[str, int]:
        return {ns(k): int(n) for k, n in v.items()}

    @model_validator(mode="after")
    def _range(self) -> "AcquisitionValue":
        lo, hi = self.yield_range
        if lo < 0 or hi < lo:
            raise ValueError("yield_range must satisfy 0 <= min <= max")
        return self

    @property
    def mean_yield(self) -> float:
        lo, hi = self.yield_range
        return (lo + hi) / 2.0


# --- minecraft-data families ------------------------------------------------------------------------------------------


class ItemValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stack_size: int = Field(ge=1, le=64)


class BlockValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hardness: float | None
    blast_resistance: float | None
    diggable: bool = True
    harvest_tools: tuple[str, ...] | None = None  # None = any tool / hand works


class EntityValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    width: float | None
    height: float | None


# --- loot summaries ---------------------------------------------------------------------------------------------------


class LootItemSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    p_any: float = Field(ge=0.0, le=1.0)  # probability at least one unit is generated
    mean: float = Field(ge=0.0)  # expected number of units


class LootSummaryValue(BaseModel):
    """Closed-form per-item summary of one loot table (luck 0, no looting)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    table: str
    pools: int = Field(ge=0)
    items: dict[str, LootItemSummary]
    unsupported: tuple[str, ...] = ()  # entry/function kinds ignored by the closed form


def parse_value(model: type[BaseModel], value: Any) -> Any:
    """Validate a fact value against its family schema."""
    return model.model_validate(value)
