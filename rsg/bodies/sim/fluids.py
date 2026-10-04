"""Cellular water and lava flow with the 1.16 mixing rules.

Mixing (core fact ``fluid.mixing``), checked immediately whenever a lava cell or one of
its neighbours changes:

* a lava SOURCE touched by water on its top or any side becomes obsidian;
* FLOWING lava touched by water on its top or a side becomes cobblestone;
* lava flowing DOWN into a water cell turns that cell into stone.

Water touching lava only from below does nothing to it, which is why the portal-cast
procedure never puts water only underneath a lava cell.

Flow (``sim.fluids``): a fluid cell spreads down first, otherwise sideways one level per
update, up to its range (water 7; lava 3 in the Overworld/End, 7 in the Nether), on its
update interval (water 5 ticks; lava 30 / 10 ticks). Flowing cells with no feeding
neighbour dry up. Two horizontal water sources over a solid floor make a new source.
World generation leaves fluids static until a neighbour changes.
"""

import math
from collections import defaultdict
from typing import TYPE_CHECKING

from rsg.core.units import Dimension

from .chunks import FALLING

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["FluidSim"]

_SIDES = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1))


class FluidSim:
    MAX_UPDATES_PER_TICK = 4000

    def __init__(self, world: "SimWorld") -> None:
        self.world = world
        reg = world.blocks
        self.reg = reg
        self.WATER, self.LAVA = reg.WATER, reg.LAVA
        self.OBSIDIAN = reg.id("minecraft:obsidian")
        self.COBBLE = reg.id("minecraft:cobblestone")
        self.STONE = reg.id("minecraft:stone")
        self.AIR = reg.AIR
        f = world.rules.fluids
        self.water_interval = int(f["water_interval_ticks"])
        self.water_range = int(f["water_range"])
        self.lava_cfg = {
            Dimension.NETHER: (int(f["lava_interval_ticks_nether"]), int(f["lava_range_nether"])),
            Dimension.OVERWORLD: (int(f["lava_interval_ticks_overworld"]), int(f["lava_range_overworld"])),
            Dimension.END: (int(f["lava_interval_ticks_overworld"]), int(f["lava_range_overworld"])),
        }
        self.queue: dict[int, set[tuple[Dimension, int, int, int]]] = defaultdict(set)

    # -- scheduling -------------------------------------------------------------------------------------------------
    def interval(self, dim: Dimension, block: int) -> int:
        return self.water_interval if block == self.WATER else self.lava_cfg[dim][0]

    def range(self, dim: Dimension, block: int) -> int:
        return self.water_range if block == self.WATER else self.lava_cfg[dim][1]

    def schedule(self, dim: Dimension, x: int, y: int, z: int, delay: int | None = None) -> None:
        store = self.world.store(dim)
        b = store.get(x, y, z)
        if b not in (self.WATER, self.LAVA):
            return
        d = self.interval(dim, b) if delay is None else delay
        self.queue[self.world.tick + max(1, d)].add((dim, x, y, z))

    def on_change(self, dim: Dimension, x: int, y: int, z: int) -> None:
        """A block changed at (x, y, z): mix-check and schedule it and its neighbours."""
        for dx, dy, dz in ((0, 0, 0), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            nx, ny, nz = x + dx, y + dy, z + dz
            if self.mix(dim, nx, ny, nz):
                continue
            self.schedule(dim, nx, ny, nz)

    # -- mixing ------------------------------------------------------------------------------------------------------
    def mix(self, dim: Dimension, x: int, y: int, z: int) -> bool:
        """Apply the lava/water rule to the lava cell at (x, y, z). Returns True when it solidified."""
        store = self.world.store(dim)
        b, m = store.get_full(x, y, z)
        if b != self.LAVA:
            return False
        touched = store.get(x, y + 1, z) == self.WATER or any(store.get(x + dx, y, z + dz) == self.WATER for dx, _, dz in _SIDES)
        if not touched:
            return False
        result = self.OBSIDIAN if m == 0 else self.COBBLE
        store.set(x, y, z, result)
        self.world.play_sound("subtitles.block.lava.extinguish", dim, (x + 0.5, y + 0.5, z + 0.5))
        self.world.record("fluid_mix", dim=dim.value, pos=(x, y, z), result=self.reg.name(result), from_source=m == 0)
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            self.schedule(dim, x + dx, y + dy, z + dz)
        return True

    # -- ticking -----------------------------------------------------------------------------------------------------
    def tick(self) -> None:
        due = self.queue.pop(self.world.tick, None)
        if not due:
            return
        for i, (dim, x, y, z) in enumerate(sorted(due, key=lambda t: (t[0].value, t[1], t[2], t[3]))):
            if i >= self.MAX_UPDATES_PER_TICK:
                break
            self.update(dim, x, y, z)

    def _feed_level(self, dim: Dimension, x: int, y: int, z: int, kind: int) -> int | None:
        """Level this flowing cell should have from its neighbours (None = dry up)."""
        store = self.world.store(dim)
        if store.get(x, y + 1, z) == kind:
            return FALLING
        best: int | None = None
        for dx, _, dz in _SIDES:
            b, m = store.get_full(x + dx, y, z + dz)
            if b != kind:
                continue
            lvl = 0 if (m == 0 or m & FALLING) else m
            if m & FALLING:
                # a falling column feeds sideways only when it rests on something solid or a source
                below = store.get(x + dx, y - 1, z + dz)
                if not (self.reg.SOLID[below] or store.get_meta(x + dx, y - 1, z + dz) == 0 and below == kind):
                    continue
            cand = lvl + 1
            if best is None or cand < best:
                best = cand
        if best is None or best > self.range(dim, kind):
            return None
        return best

    def update(self, dim: Dimension, x: int, y: int, z: int) -> None:
        store = self.world.store(dim)
        b, m = store.get_full(x, y, z)
        if b not in (self.WATER, self.LAVA):
            return
        if b == self.LAVA and self.mix(dim, x, y, z):
            return
        kind = b
        if m != 0:  # flowing: re-derive level, possibly drying up or becoming a source
            if kind == self.WATER:
                sources = sum(1 for dx, _, dz in _SIDES if store.get_full(x + dx, y, z + dz) == (self.WATER, 0))
                below = store.get(x, y - 1, z)
                if sources >= 2 and (self.reg.SOLID[below] or store.get_full(x, y - 1, z) == (self.WATER, 0)):
                    store.set(x, y, z, kind, 0)
                    self._neighbours_changed(dim, x, y, z)
                    return
            lvl = self._feed_level(dim, x, y, z, kind)
            if lvl is None:
                store.set(x, y, z, self.AIR)
                self._neighbours_changed(dim, x, y, z)
                return
            if lvl != m:
                store.set(x, y, z, kind, lvl)
                self._neighbours_changed(dim, x, y, z)
                m = lvl
        self._spread(dim, x, y, z, kind, m)

    def _neighbours_changed(self, dim: Dimension, x: int, y: int, z: int) -> None:
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            if not self.mix(dim, x + dx, y + dy, z + dz):
                self.schedule(dim, x + dx, y + dy, z + dz)

    def _replaceable(self, b: int, kind: int) -> bool:
        if b == self.AIR or b == self.reg.FIRE:
            return True
        return self.reg.REPLACEABLE[b] and not self.reg.FLUID[b]

    def _spread(self, dim: Dimension, x: int, y: int, z: int, kind: int, m: int) -> None:
        store = self.world.store(dim)
        if y - 1 >= 0:
            bb, bm = store.get_full(x, y - 1, z)
            if kind == self.LAVA and bb == self.WATER:
                store.set(x, y - 1, z, self.STONE)
                self.world.record("fluid_mix", dim=dim.value, pos=(x, y - 1, z), result="minecraft:stone", from_source=False)
                self._neighbours_changed(dim, x, y - 1, z)
                return
            if self._replaceable(bb, kind) or (bb == kind and bm != 0 and not bm & FALLING):
                store.set(x, y - 1, z, kind, FALLING | 1)
                self._neighbours_changed(dim, x, y - 1, z)
                self.world.on_fluid_entered(dim, x, y - 1, z, kind)
                if not (self.reg.SOLID[bb] or bb == kind):
                    return
                return
        level = 0 if (m == 0 or m & FALLING) else m
        nxt = level + 1
        if nxt > self.range(dim, kind):
            return
        for dx, _, dz in _SIDES:
            nx, nz = x + dx, z + dz
            nb, nm = store.get_full(nx, y, nz)
            if self._replaceable(nb, kind) or (nb == kind and nm != 0 and not nm & FALLING and nm > nxt):
                if kind == self.WATER and nb == self.LAVA:
                    continue
                store.set(nx, y, nz, kind, nxt)
                self._neighbours_changed(dim, nx, y, nz)
                self.world.on_fluid_entered(dim, nx, y, nz, kind)
