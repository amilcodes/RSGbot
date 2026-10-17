"""Game numbers for the motor layer, resolved from facts (never literals in code).

:class:`MotorFacts` looks every id up in the run's :class:`~rsg.core.knowledge.FactBase`
first (core facts, the knowledge module's ``data/facts/`` and validation overlays) and falls
back to the module's own table ``rsg/motor/data/motor_facts.yaml`` for the ids no other file
carries yet (player geometry, reach, speeds, the container slot layout, recipe patterns).
Untested or conflicting facts resolve to their conservative values (``FactBase.value``).

Typed accessors (``eye_height``, ``block_reach``, ``slot_layout`` ...) keep the call sites
readable; ``used_ids`` records every id that was read so outcomes can cite them.
"""

from __future__ import annotations

import fnmatch
import functools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from rsg.core.errors import FactNotFound
from rsg.core.knowledge import FactBase, FactLookup

MOTOR_FACTS_PATH = Path(__file__).resolve().parent / "data" / "motor_facts.yaml"


@functools.cache
def load_motor_facts() -> FactBase:
    """The module's own fact table (schema-checked by ``FactBase.load``)."""
    return FactBase.load([MOTOR_FACTS_PATH])


@dataclass(frozen=True)
class SectionRange:
    """An inclusive window-slot range of one screen section (e.g. the hotbar)."""

    first: int
    last: int

    def ids(self) -> list[int]:
        return list(range(self.first, self.last + 1))

    def __contains__(self, slot_id: object) -> bool:
        return isinstance(slot_id, int) and self.first <= slot_id <= self.last


@dataclass(frozen=True)
class ScreenLayout:
    """Protocol slot sections of one container screen."""

    screen: str
    sections: Mapping[str, SectionRange]
    grid_width: int | None = None

    def section(self, name: str) -> SectionRange | None:
        return self.sections.get(name)

    def ids(self, *names: str) -> list[int]:
        out: list[int] = []
        for n in names:
            r = self.sections.get(n)
            if r is not None:
                out.extend(r.ids())
        return out

    def player_ids(self) -> list[int]:
        """Hotbar then main inventory slots (the order vanilla quick-move fills)."""
        return self.ids("hotbar", "main")

    def section_of(self, slot_id: int) -> str | None:
        for name, r in self.sections.items():
            if slot_id in r:
                return name
        return None

    def hotbar_slot_id(self, index: int) -> int | None:
        r = self.sections.get("hotbar")
        if r is None or not 0 <= index <= r.last - r.first:
            return None
        return r.first + index

    def grid_cell(self, row: int, col: int) -> int | None:
        """Window slot of crafting-grid cell (row, col), row-major from the top-left."""
        g = self.sections.get("grid")
        if g is None or self.grid_width is None:
            return None
        if not (0 <= row < self.grid_width and 0 <= col < self.grid_width):
            return None
        return g.first + row * self.grid_width + col


class MotorFacts:
    """Fact lookups for the primitives: run FactBase first, then the motor table."""

    def __init__(self, facts: FactBase | None = None, *, local: FactBase | None = None) -> None:
        self.facts = facts
        self.local = local if local is not None else load_motor_facts()
        self.used_ids: set[str] = set()

    # -- generic ------------------------------------------------------------------------------------
    def lookup(self, fact_id: str) -> FactLookup:
        for base in (self.facts, self.local):
            if base is not None and fact_id in base:
                self.used_ids.add(fact_id)
                return base.value(fact_id)
        raise FactNotFound(fact_id)

    def value(self, fact_id: str) -> Any:
        return self.lookup(fact_id).value

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id} is not numeric")
        return float(v)

    def has(self, fact_id: str) -> bool:
        return any(b is not None and fact_id in b for b in (self.facts, self.local))

    def field(self, fact_id: str, key: str) -> Any:
        v = self.value(fact_id)
        if not isinstance(v, Mapping) or key not in v:
            raise FactNotFound(f"{fact_id}[{key}]")
        return v[key]

    # -- player geometry -----------------------------------------------------------------------------
    @property
    def eye_height(self) -> float:
        return self.num("player.eye_height")

    @property
    def sneak_eye_height(self) -> float:
        return self.num("player.sneak_eye_height")

    def eye_height_for(self, sneaking: bool) -> float:
        return self.sneak_eye_height if sneaking else self.eye_height

    @property
    def player_width(self) -> float:
        return self.num("player.width")

    @property
    def player_height(self) -> float:
        return self.num("player.height")

    @property
    def block_reach(self) -> float:
        return self.num("player.block_reach")

    @property
    def entity_reach(self) -> float:
        return self.num("player.entity_reach")

    @property
    def step_height(self) -> float:
        return self.num("player.step_height")

    def speed_bps(self, gait: str) -> float:
        """``walk`` / ``sneak`` / ``sprint`` ground speed in blocks per second."""
        return float(self.field("player.movement_speeds", f"{gait}_bps"))

    def use_ticks(self, kind: str) -> int:
        """Ticks to hold use for ``eat`` or ``drink``."""
        return int(self.field("player.use_duration_ticks", kind))

    @property
    def f3_target_range(self) -> float:
        return self.num("f3.targeted_block_range")

    @property
    def facing_precision(self) -> float:
        return self.num("f3.facing_precision_deg")

    # -- core facts used by the primitives and reflexes ------------------------------------------------
    def creeper_fuse(self) -> Mapping[str, float]:
        v = self.value("creeper.fuse")
        return {k: float(x) for k, x in dict(v).items()}

    @property
    def shield_raise_ticks(self) -> int:
        from rsg.core.units import seconds_to_ticks

        return max(1, seconds_to_ticks(self.num("shield.raise_delay_s")))

    @property
    def smelt_seconds(self) -> float:
        return self.num("smelting.seconds_per_item")

    @property
    def lethal_fall_blocks(self) -> float:
        return self.num("fall.lethal_distance")

    # -- tables -------------------------------------------------------------------------------------------
    def slot_layout(self, screen: str) -> ScreenLayout | None:
        table = self.value("motor.gui.slot_layout")
        raw = table.get(screen) if isinstance(table, Mapping) else None
        if raw is None:
            return None
        sections = {k: SectionRange(int(v[0]), int(v[1])) for k, v in raw.items() if isinstance(v, (list, tuple))}
        gw = raw.get("grid_width")
        return ScreenLayout(screen=screen, sections=sections, grid_width=int(gw) if gw is not None else None)

    def recipe(self, item: str) -> Mapping[str, Any] | None:
        table = self.value("motor.recipe_patterns")
        r = table.get(item) if isinstance(table, Mapping) else None
        return dict(r) if r is not None else None

    def recipes(self, item: str) -> list[Mapping[str, Any]]:
        """Every recipe for ``item``: the main one, then the alternatives keyed ``item#name`` (e.g. gold ingots from nine
        nuggets beside the gold-block one)."""
        table = self.value("motor.recipe_patterns")
        if not isinstance(table, Mapping):
            return []
        return [dict(r) for k, r in table.items() if k == item or str(k).startswith(item + "#")]

    def tag_members(self, ref: str) -> tuple[str, ...]:
        """Members of ``#name`` (``tag.items.<name>``); a plain item id resolves to itself."""
        if not ref.startswith("#"):
            return (ref,)
        name = ref[1:].removeprefix("minecraft:")
        try:
            return tuple(str(x) for x in self.value(f"tag.items.{name}"))
        except FactNotFound:
            return ()

    def _list(self, fact_id: str) -> tuple[str, ...]:
        try:
            return tuple(str(x) for x in self.value(fact_id))
        except FactNotFound:
            return ()

    def is_falling_block(self, block_id: str | None) -> bool:
        return block_id is not None and block_id in self._list("motor.falling_blocks")

    def is_unbreakable(self, block_id: str | None) -> bool:
        return block_id is not None and block_id in self._list("motor.unbreakable_blocks")

    def is_piglin_guarded(self, block_id: str | None) -> bool:
        if block_id is None:
            return False
        guarded = self._list("motor.piglin_guarded_blocks")
        return block_id in guarded or (block_id.endswith("_shulker_box") and "minecraft:shulker_box" in guarded)

    def is_guarded_container(self, block_id: str | None) -> bool:
        """A container whose opening angers piglins (chest, barrel, shulker box ...)."""
        if block_id is None:
            return False
        c = self._list("motor.piglin_guarded_containers")
        return block_id in c or (block_id.endswith("_shulker_box") and "minecraft:shulker_box" in c)

    def explodes_on_use(self, block_id: str | None, dimension: str | None) -> str | None:
        """The safe home dimension of ``block_id`` when using it in ``dimension`` would make it
        explode (a bed outside the Overworld, a respawn anchor outside the Nether), else
        ``None``. An unknown ``dimension`` counts as unsafe (fail closed)."""
        if block_id is None:
            return None
        try:
            table = self.value("motor.explosive_use_blocks")
        except FactNotFound:
            return None
        for pat, home in dict(table).items():
            if fnmatch.fnmatchcase(block_id, str(pat)) and (dimension is None or str(dimension) != str(home)):
                return str(home)
        return None

    def is_inert_use_item(self, item: str | None) -> bool:
        """An item with no use action of its own (use falls through to the offhand)."""
        return item is not None and any(fnmatch.fnmatchcase(item, pat) for pat in self._list("motor.inert_use_items"))

    def wall_blocks(self) -> tuple[str, ...]:
        """Blocks the reflexes may place as a wall or roof."""
        return self._list("motor.reflex_wall_blocks")

    def stack_size(self, item: str) -> int | None:
        """Maximum stack size of ``item`` from the knowledge item facts (``item.<name>``,
        written by the minecraft-data importer), or ``None`` when no fact carries it."""
        name = re.sub(r"[^a-z0-9_]+", "_", item.split(":", 1)[-1].lower()).strip("_")  # same id as knowledge.schema.item_fact_id
        fid = f"item.{name}"
        if not self.has(fid):
            return None
        v = self.value(fid)
        if isinstance(v, Mapping) and isinstance(v.get("stack_size"), int):
            return int(v["stack_size"])
        return None

    @property
    def max_air_bubbles(self) -> int:
        return int(self.num("player.max_air_bubbles"))

    def breath_cloud_radius(self) -> float:
        """The largest dragon-breath cloud radius (conservative when the fact is untested)."""
        v = self.value("dragon.breath_cloud_radius")
        return max(float(x) for x in dict(v).values())

    def fov_range(self) -> tuple[int, int]:
        v = self.value("options.fov_range")
        return int(v["min"]), int(v["max"])

    def end_ring_radius(self) -> float:
        """Radius of the End pillar ring (``end.pillars.ring_radius``)."""
        return float(self.field("end.pillars", "ring_radius"))

    def nether_lava_sea_y(self) -> int:
        return int(self.num("nether.lava_sea_y"))

    def enderman_look_range(self) -> float:
        return float(self.field("enderman.provoke_look", "range_blocks"))

    def is_flammable(self, item: str) -> bool:
        """Conservative flammability of a placeable block item (Nether woods excluded)."""
        if item in self.tag_members("#non_flammable_wood"):
            return False
        return any(fnmatch.fnmatchcase(item, pat) for pat in self._list("motor.flammable_block_patterns"))
