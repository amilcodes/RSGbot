"""Stronghold stub: a tree of rooms on a square lattice rooted at the starter staircase.

* The root room's cell contains the starter-staircase chunk's offsets from the core fact
  ``stronghold.staircase_chunk_offset`` (staircase at (4, 4), dig at (3, 3)), so digging at
  (3, 3) from the surface lands in the root room.
* The portal room sits exactly ``portal_depth`` rooms from the root (drawn per seed from
  the calibrated pmf, so it is never within five rooms).
* Room 1 is a five-way crossing; other rooms are corridors, stairs, crossings, libraries
  (dead ends), prisons, fountains and chest corridors (``sim.stronghold.room_weights``).
* Neighbouring rooms connect through 3x3 openings carved in both walls.
"""

import random
from dataclasses import dataclass, field
from typing import Any

__all__ = ["Room", "StrongholdLayout", "generate_layout"]

_DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


@dataclass
class Room:
    id: int
    cell: tuple[int, int]
    depth: int
    kind: str
    parent: int | None
    children: list[int] = field(default_factory=list)

    def exits(self, layout: "StrongholdLayout") -> list[tuple[int, int]]:
        """Directions (dx, dz) of openings (parent and children)."""
        out = []
        for other in ([self.parent] if self.parent is not None else []) + self.children:
            oc = layout.rooms[other].cell
            out.append((oc[0] - self.cell[0], oc[1] - self.cell[1]))
        return out


@dataclass
class StrongholdLayout:
    origin: tuple[int, int, int]  # world x, floor y, z of the root cell's north-west corner
    cell: int
    room_height: int
    portal_room_height: int
    rooms: list[Room]
    portal_room: int

    def room_box(self, room: Room) -> tuple[int, int, int, int, int, int]:
        """(x0, y0, z0, x1, y1, z1) inclusive, walls included."""
        x0 = self.origin[0] + room.cell[0] * self.cell
        z0 = self.origin[2] + room.cell[1] * self.cell
        h = self.portal_room_height if room.kind == "portal_room" else self.room_height
        return (x0, self.origin[1], z0, x0 + self.cell - 1, self.origin[1] + h - 1, z0 + self.cell - 1)

    def room_center(self, room: Room) -> tuple[float, float, float]:
        x0, y0, z0, x1, _, z1 = self.room_box(room)
        return ((x0 + x1 + 1) / 2.0, y0 + 1.0, (z0 + z1 + 1) / 2.0)

    def room_at(self, x: float, y: float, z: float) -> Room | None:
        for r in self.rooms:
            x0, y0, z0, x1, y1, z1 = self.room_box(r)
            if x0 <= x < x1 + 1 and z0 <= z < z1 + 1 and y0 <= y < y1 + 1:
                return r
        return None

    def path_to_portal(self) -> list[int]:
        out = []
        cur: int | None = self.portal_room
        while cur is not None:
            out.append(cur)
            cur = self.rooms[cur].parent
        return list(reversed(out))


def generate_layout(
    rng: random.Random,
    chunk: tuple[int, int],
    floor_y: int,
    portal_depth: int,
    cfg: dict[str, Any],
) -> StrongholdLayout:
    cell = int(cfg["cell"])
    origin = (chunk[0] * 16, int(floor_y), chunk[1] * 16)
    weights: dict[str, float] = {k: float(v) for k, v in cfg["room_weights"].items()}
    total_lo, total_hi = (int(v) for v in cfg["rooms"])
    target_total = rng.randint(total_lo, total_hi)
    max_children = int(cfg["max_children"])
    for _attempt in range(200):
        rooms: list[Room] = [Room(0, (0, 0), 0, "starter", None)]
        used = {(0, 0): 0}
        ok = True
        # main path to the portal room
        for d in range(1, portal_depth + 1):
            prev = rooms[-1]
            options = [(prev.cell[0] + dx, prev.cell[1] + dz) for dx, dz in _DIRS if (prev.cell[0] + dx, prev.cell[1] + dz) not in used]
            # keep the path from folding into a dead pocket: prefer cells with free neighbours
            options = [c for c in options if any((c[0] + dx, c[1] + dz) not in used for dx, dz in _DIRS)] or options
            if not options:
                ok = False
                break
            c = options[rng.randrange(len(options))]
            kind = "five_way" if d == 1 else ("portal_room" if d == portal_depth else "")
            r = Room(len(rooms), c, d, kind, prev.id)
            prev.children.append(r.id)
            rooms.append(r)
            used[c] = r.id
        if not ok:
            continue
        portal_id = rooms[-1].id
        # branches
        guard = 0
        while len(rooms) < target_total and guard < 2000:
            guard += 1
            host = rooms[rng.randrange(len(rooms))]
            if host.kind == "portal_room" or host.depth >= 14 or len(host.children) >= max_children:
                continue
            options = [(host.cell[0] + dx, host.cell[1] + dz) for dx, dz in _DIRS if (host.cell[0] + dx, host.cell[1] + dz) not in used]
            if not options:
                continue
            c = options[rng.randrange(len(options))]
            r = Room(len(rooms), c, host.depth + 1, "", host.id)
            host.children.append(r.id)
            rooms.append(r)
            used[c] = r.id
        names = sorted(weights)
        for r in rooms:
            if r.kind:
                continue
            if len(r.children) >= 2:
                r.kind = "five_way" if rng.random() < 0.5 else "crossing"
            elif not r.children and rng.random() < 0.35:
                r.kind = "library" if rng.random() < 0.5 else ("prison" if rng.random() < 0.5 else "chest_corridor")
            else:
                pick = rng.random() * sum(weights[n] for n in names)
                acc = 0.0
                for n in names:
                    acc += weights[n]
                    if pick < acc:
                        r.kind = n
                        break
                if r.kind in ("five_way", "crossing") and len(r.children) < 2:
                    r.kind = "corridor"
                if r.kind == "library" and r.children:
                    r.kind = "corridor"
        return StrongholdLayout(origin, cell, int(cfg["room_height"]), int(cfg["portal_room_height"]), rooms, portal_id)
    raise RuntimeError("could not lay out a stronghold")
