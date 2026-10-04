"""Block and item registries built from the ``sim.blocks`` / ``sim.items`` fact tables.

Blocks are stored in chunk arrays as small integers (``uint8``); :class:`BlockRegistry`
maps ids to names and precomputes per-id property tuples (``solid``, ``opaque`` ...) for
the hot paths (collision, ray casts, vectorised scans).
"""

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .rules import SimRules

__all__ = ["BlockDef", "BlockRegistry", "ItemDef", "ItemRegistry", "Tool"]


@dataclass(frozen=True)
class BlockDef:
    id: int
    name: str
    hardness: float
    blast_resistance: float
    tool: str | None
    tier: int | None
    solid: bool
    opaque: bool
    replaceable: bool
    fluid: str | None
    height: float
    gravity: bool
    light: int
    flammable: bool
    gui: str | None
    entity: str | None
    portal: str | None
    bed: bool
    magma: bool
    angers_piglins: bool
    fall_factor: float
    drop: Any  # None | str | [item, min, max]
    drop_special: str | None
    drop_chance: tuple[str, float] | None

    @property
    def unbreakable(self) -> bool:
        return self.hardness < 0


class BlockRegistry:
    def __init__(self, rules: SimRules) -> None:
        table: dict[str, dict[str, Any]] = rules.table("blocks")
        self.defs: list[BlockDef] = []
        self.by_name: dict[str, int] = {}
        for i, (name, p) in enumerate(table.items()):
            if i > 255:
                raise ValueError("more than 256 block types do not fit the uint8 chunk arrays")
            solid = bool(p.get("solid", True))
            dc = p.get("drop_chance")
            d = BlockDef(
                id=i,
                name=name,
                hardness=float(p.get("h", 0)),
                blast_resistance=float(p.get("r", 0)),
                tool=p.get("tool"),
                tier=p.get("tier"),
                solid=solid,
                opaque=bool(p.get("opaque", solid)),
                replaceable=bool(p.get("replaceable", False)),
                fluid=p.get("fluid"),
                height=float(p.get("height", 1.0 if solid else 0.0)),
                gravity=bool(p.get("gravity", False)),
                light=int(p.get("light", 0)),
                flammable=bool(p.get("flammable", False)),
                gui=p.get("gui"),
                entity=p.get("entity"),
                portal=p.get("portal"),
                bed=bool(p.get("bed", False)),
                magma=bool(p.get("magma", False)),
                angers_piglins=bool(p.get("angers_piglins", False)),
                fall_factor=float(p.get("fall_factor", 1.0)),
                drop=p.get("drop", name),
                drop_special=p.get("drop_special"),
                drop_chance=(str(dc[0]), float(dc[1])) if dc else None,
            )
            self.defs.append(d)
            self.by_name[name] = i
        n = len(self.defs)
        self.SOLID = tuple(d.solid for d in self.defs)
        self.OPAQUE = tuple(d.opaque for d in self.defs)
        self.HEIGHT = tuple(d.height for d in self.defs)
        self.FLUID = tuple(d.fluid for d in self.defs)
        self.REPLACEABLE = tuple(d.replaceable for d in self.defs)
        self.solid_np = np.array(self.SOLID + (False,) * (256 - n), dtype=bool)
        self.opaque_np = np.array(self.OPAQUE + (False,) * (256 - n), dtype=bool)
        self.AIR = self.by_name["minecraft:air"]
        self.WATER = self.by_name["minecraft:water"]
        self.LAVA = self.by_name["minecraft:lava"]
        self.FIRE = self.by_name["minecraft:fire"]

    def __getitem__(self, key: int | str) -> BlockDef:
        if isinstance(key, str):
            return self.defs[self.by_name[key]]
        return self.defs[key]

    def id(self, name: str) -> int:
        try:
            return self.by_name[name]
        except KeyError as exc:
            raise KeyError(f"unknown sim block {name!r}") from exc

    def name(self, block_id: int) -> str:
        return self.defs[block_id].name

    def ids(self, *names: str) -> frozenset[int]:
        return frozenset(self.by_name[n] for n in names if n in self.by_name)

    def __contains__(self, name: str) -> bool:
        return name in self.by_name


@dataclass(frozen=True)
class Tool:
    kind: str  # pickaxe | axe | shovel | sword | hoe | shears
    tier: str
    level: int
    mining_speed: float
    attack_damage: float
    attack_speed: float


@dataclass(frozen=True)
class ItemDef:
    name: str
    stack: int
    tool: Tool | None = None
    durability: int = 0
    armor_slot: str | None = None
    armor: float = 0.0
    toughness: float = 0.0
    food: tuple[int, float] | None = None
    places: str | None = None
    tags: frozenset[str] = field(default_factory=frozenset)


class ItemRegistry:
    """Item properties. Unknown items are allowed (stack 64, no special behaviour)."""

    def __init__(self, rules: SimRules, blocks: BlockRegistry) -> None:
        self.rules = rules
        self.blocks = blocks
        t = rules.table("items")
        self._default_stack = int(t["default_stack"])
        self._stack16 = frozenset(t["stack16"])
        self._stack1 = frozenset(t["stack1"])
        tiers = rules.table("tool_tiers")
        self._tools: dict[str, Tool] = {}
        for name, (kind, tier, dmg, spd) in t["tools"].items():
            tt = tiers[tier]
            self._tools[name] = Tool(kind, tier, int(tt["level"]), float(tt["speed"]), float(dmg), float(spd))
        self._durability: dict[str, int] = dict(t["durability"])
        for name, tool in self._tools.items():
            self._durability.setdefault(name, int(tiers[tool.tier]["durability"]))
        self._armor: dict[str, tuple[str, float, float]] = {k: (v[0], float(v[1]), float(v[2])) for k, v in t["armor"].items()}
        self._places: dict[str, str | None] = dict(t["places"])
        self.tags: dict[str, frozenset[str]] = {k: frozenset(v) for k, v in rules.table("tags").items()}
        self._cache: dict[str, ItemDef] = {}

    def get(self, name: str) -> ItemDef:
        d = self._cache.get(name)
        if d is not None:
            return d
        tool = self._tools.get(name)
        if name in self._stack1 or tool is not None or name in self._armor:
            stack = 1
        elif name in self._stack16:
            stack = 16
        else:
            stack = self._default_stack
        armor = self._armor.get(name)
        if name in self._places:
            places = self._places[name]
        else:
            places = name if (name in self.blocks and self.blocks[name].solid and not self.blocks[name].fluid) else None
            if name in ("minecraft:torch",):
                places = name
        d = ItemDef(
            name=name,
            stack=stack,
            tool=tool,
            durability=int(self._durability.get(name, 0)),
            armor_slot=armor[0] if armor else None,
            armor=armor[1] if armor else 0.0,
            toughness=armor[2] if armor else 0.0,
            food=self.rules.foods.get(name),
            places=places,
            tags=frozenset(tag for tag, members in self.tags.items() if name in members),
        )
        self._cache[name] = d
        return d

    def matches(self, item: str, ingredient: str) -> bool:
        """``ingredient`` is an item id or ``#tag``."""
        if ingredient.startswith("#"):
            return item in self.tags.get(ingredient[1:], frozenset())
        return item == ingredient

    def stack_size(self, name: str) -> int:
        return self.get(name).stack
