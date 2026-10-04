"""Item identities, stacks, slot readings and the irreplaceable-item policy.

Item ids are namespaced 1.16.1 registry names (``minecraft:ender_pearl``). Potions are
one id with a ``variant`` (``minecraft:potion`` + ``fire_resistance``), because the
perception layer recognises them by icon/tooltip, not by NBT.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

ItemId = str


class ItemStack(BaseModel):
    model_config = ConfigDict(frozen=True)

    item: ItemId
    count: int = Field(ge=1, le=64)
    variant: str | None = None  # e.g. potion type "fire_resistance" / "long_fire_resistance"
    damage: int | None = None  # tool damage if readable from the durability bar

    @property
    def key(self) -> tuple[ItemId, str | None]:
        return (self.item, self.variant)


class SlotState(StrEnum):
    EMPTY = "empty"
    STACK = "stack"
    UNKNOWN = "unknown"  # not visible / not readable: never treated as empty


class SlotReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    state: SlotState
    stack: ItemStack | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check(self) -> "SlotReading":
        if self.state is SlotState.STACK and self.stack is None:
            raise ValueError("STACK slot needs a stack")
        if self.state is not SlotState.STACK and self.stack is not None:
            raise ValueError("EMPTY/UNKNOWN slot must not carry a stack")
        return self

    @classmethod
    def unknown(cls) -> "SlotReading":
        return cls(state=SlotState.UNKNOWN, confidence=0.0)

    @classmethod
    def empty(cls, confidence: float = 1.0) -> "SlotReading":
        return cls(state=SlotState.EMPTY, confidence=confidence)

    @classmethod
    def of(cls, item: ItemId, count: int, variant: str | None = None, confidence: float = 1.0) -> "SlotReading":
        return cls(state=SlotState.STACK, stack=ItemStack(item=item, count=count, variant=variant), confidence=confidence)


# --- policy constants ---------------------------------------------------------------------------

IRREPLACEABLE_ITEMS: frozenset[tuple[ItemId, str | None]] = frozenset(
    {
        ("minecraft:ender_pearl", None),
        ("minecraft:blaze_rod", None),
        ("minecraft:blaze_powder", None),
        ("minecraft:ender_eye", None),
        ("minecraft:potion", "fire_resistance"),
        ("minecraft:potion", "long_fire_resistance"),
        ("minecraft:splash_potion", "fire_resistance"),
        ("minecraft:splash_potion", "long_fire_resistance"),
    }
)
"""Finished objectives. Supervisor invariant INV-A: always in the inventory or in a sealed
chest beside the active respawn point, never in one unprotected container."""

KIT_CRITICAL_ITEMS: frozenset[ItemId] = frozenset(
    {
        "minecraft:bucket",
        "minecraft:water_bucket",
        "minecraft:lava_bucket",
        "minecraft:flint_and_steel",
        "minecraft:iron_pickaxe",
        "minecraft:stone_pickaxe",
        "minecraft:shield",
        "minecraft:stone_axe",
        "minecraft:iron_axe",
        "minecraft:bow",
        "minecraft:arrow",
        "minecraft:snowball",
        "minecraft:oak_boat",
        "minecraft:white_bed",
        "minecraft:golden_boots",
        "minecraft:obsidian",
    }
)
"""Expensive kit; mirrored in the spare-kit chest at each base (invariant INV-D)."""

BED_ITEM_SUFFIX = "_bed"
SWORD_ITEM_SUFFIX = "_sword"
GOLD_ARMOUR_ITEMS: frozenset[ItemId] = frozenset(
    {"minecraft:golden_boots", "minecraft:golden_helmet", "minecraft:golden_chestplate", "minecraft:golden_leggings"}
)


def is_bed(item: ItemId) -> bool:
    return item.endswith(BED_ITEM_SUFFIX)


def is_sword(item: ItemId) -> bool:
    return item.endswith(SWORD_ITEM_SUFFIX)


def is_irreplaceable(item: ItemId, variant: str | None = None) -> bool:
    return (item, variant) in IRREPLACEABLE_ITEMS
