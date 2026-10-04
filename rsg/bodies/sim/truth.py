"""Privileged ground-truth queries over a SimWorld, for tests, scenario acceptance and
offline evaluation. NEVER an agent input: skills must learn the same things from the
observation channels. Everything here reads world internals directly.
"""

import math
from collections import deque
from typing import Any

from rsg.core.units import Dimension

from .chunks import META_EYE
from .entities import ItemEntity
from .mobs import Mob, Piglin
from .player import DeathRecord, SpawnPoint
from .world import PortalRecord, SimWorld

__all__ = ["SimTruthView"]


class SimTruthView:
    def __init__(self, world: SimWorld) -> None:
        self.world = world

    # -- player -----------------------------------------------------------------------------------------------------
    @property
    def alive(self) -> bool:
        return self.world.player.alive

    @property
    def dim(self) -> Dimension:
        return self.world.player.dim

    @property
    def pos(self) -> tuple[float, float, float]:
        return self.world.player.pos

    @property
    def health(self) -> float:
        return self.world.player.health

    def count(self, item: str, variant: str | None = None, *, any_variant: bool = False) -> int:
        return self.world.player.inventory.count(item, variant, any_variant=any_variant)

    def wears(self, item: str) -> bool:
        return any(s is not None and s.item == item for s in self.world.player.inventory.armor.values())

    @property
    def deaths(self) -> list[DeathRecord]:
        return list(self.world.player.deaths)

    @property
    def respawn_point(self) -> SpawnPoint | None:
        return self.world.player.spawn

    def respawn_near(self, pos: tuple[float, float, float], radius: float, dim: Dimension = Dimension.OVERWORLD) -> bool:
        sp = self.world.player.spawn
        return sp is not None and sp.dim is dim and math.dist((sp.bed[0] + 0.5, sp.bed[1], sp.bed[2] + 0.5), pos) <= radius

    # -- world --------------------------------------------------------------------------------------------------------
    def lit_portals(self, dim: Dimension) -> list[PortalRecord]:
        st = self.world.store(dim)
        NP = self.world.blocks.id("minecraft:nether_portal")
        return [p for p in self.world.portals if p.dim is dim and st.get(*p.anchor) == NP]

    def portal_near(self, dim: Dimension, pos: tuple[float, float, float], radius: float) -> PortalRecord | None:
        for p in self.lit_portals(dim):
            if math.dist((p.anchor[0] + 0.5, p.anchor[1], p.anchor[2] + 0.5), pos) <= radius:
                return p
        return None

    def frames_filled(self, center: tuple[int, int, int], dim: Dimension = Dimension.OVERWORLD) -> int:
        return self.world.frames_filled(dim, center)

    def end_portal_active(self, center: tuple[int, int, int], dim: Dimension = Dimension.OVERWORLD) -> bool:
        return self.world.block_name(dim, *center) == "minecraft:end_portal"

    def chests_near(self, dim: Dimension, pos: tuple[float, float, float], radius: float) -> list[tuple[tuple[int, int, int], dict[str, int]]]:
        st = self.world.store(dim)
        out = []
        for be in st.block_entities.values():
            if be.kind == "chest" and math.dist((be.pos[0] + 0.5, be.pos[1] + 0.5, be.pos[2] + 0.5), pos) <= radius:
                counts: dict[str, int] = {}
                for s in be.data.get("slots", []):
                    if s:
                        counts[s.item] = counts.get(s.item, 0) + s.count
                out.append((be.pos, counts))
        return out

    def sealed_chest_near(self, dim: Dimension, pos: tuple[float, float, float], radius: float) -> bool:
        """A chest within ``radius`` that is enclosed by solid blocks (no open neighbour)."""
        st = self.world.store(dim)
        solid = self.world.blocks.SOLID
        for cpos, _ in self.chests_near(dim, pos, radius):
            x, y, z = cpos
            sides = [(x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y + 1, z), (x, y - 1, z)]
            if sum(1 for c in sides if solid[st.get(*c)]) >= 5:
                return True
        return False

    def items_on_ground(self, item: str | None = None, *, dim: Dimension | None = None, near: tuple[float, float, float] | None = None, radius: float = math.inf) -> list[ItemEntity]:
        out = []
        for e in self.world.entities.values():
            if isinstance(e, ItemEntity) and not e.removed and (item is None or e.stack.item == item) and (dim is None or e.dim is dim):
                if near is None or math.dist(near, e.pos) <= radius:
                    out.append(e)
        return out

    def ground_count(self, item: str, **kw: Any) -> int:
        return sum(e.stack.count for e in self.items_on_ground(item, **kw))

    def mobs(self, kind: str | None = None, dim: Dimension | None = None) -> list[Mob]:
        return self.world.mobs(kind, dim)

    def piglins_angered(self) -> int:
        return len(self.world.events("piglin_angered"))

    def barters(self) -> list[dict[str, Any]]:
        return [e.data for e in self.world.events("barter")]

    @property
    def dragon_dead(self) -> bool:
        return self.world.dragon_killed

    @property
    def credits_seen(self) -> bool:
        return self.world.player.credits_seen

    @property
    def slept(self) -> bool:
        return bool(self.world.events("slept"))

    def stronghold_room(self, index: int = 0) -> Any:
        """The stronghold room the player stands in (None outside)."""
        layout = self.world.structures.stronghold_layouts.get(index)
        if layout is None or self.world.player.dim is not Dimension.OVERWORLD:
            return None
        p = self.world.player
        return layout.room_at(p.x, p.y + 0.5, p.z)

    def enclosed(self, max_cells: int = 64) -> bool:
        """True when the air pocket around the player is bounded (sealed in, roofed)."""
        w = self.world
        p = w.player
        st = w.store(p.dim)
        solid = w.blocks.SOLID
        start = (math.floor(p.x), math.floor(p.y + 0.1), math.floor(p.z))
        seen = {start}
        q: deque[tuple[int, int, int]] = deque([start])
        while q:
            x, y, z = q.popleft()
            if p.dim is Dimension.OVERWORLD and st.sky_exposed(x, y, z):
                return False
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                n = (x + dx, y + dy, z + dz)
                if n in seen or solid[st.get(*n)]:
                    continue
                seen.add(n)
                if len(seen) > max_cells:
                    return False
                q.append(n)
        return True

    def inside_pillar_ring(self) -> bool:
        p = self.world.player
        return p.dim is Dimension.END and math.hypot(p.x, p.z) < float(self.world.rules.end_pillars["ring_radius"])

    def summary(self) -> dict[str, Any]:
        w = self.world
        return {
            "tick": w.tick,
            "player": w.player.snapshot(),
            "deaths": [(d.cause.value, d.dim.value) for d in w.player.deaths],
            "dragon_killed": w.dragon_killed,
            "credits": w.player.credits_seen,
            "portals": [(p.dim.value, p.anchor) for p in w.portals],
        }
