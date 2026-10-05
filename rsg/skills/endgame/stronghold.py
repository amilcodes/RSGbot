"""Finding the portal room: a depth-first search of the stronghold's room tree.

``endgame.stronghold_dfs``
    Depth-first from the room the dig entered (the starter, then the five-way) with a depth
    limit of ``dfs_max_depth`` rooms (10, the ``stronghold.branch_depth`` deadline):

    * every room is read with a **range scan**: the crosshair swept around at body height,
      the F3 targeted block giving the distance of each ray; runs of rays reaching well past
      the walls are the exits (:func:`~.geometry.find_exits`), and the scan's centroid is the
      room's centre. Detections seen during the scan classify the room: end portal frames
      (the portal room: stop), bookshelves (a library: turn back), iron bars;
    * exits are ordered: an exit toward frames / a spawner first, then toward silverfish or
      lava subtitles (a tie-breaker the tutorials give), straight ahead before turns, and,
      when ``use_pie_chart`` is on, a Shift+F3 spawner reading as the last tie-breaker only;
    * rooms with three or more exits count as five-ways: the hidden-room rule is applied when
      one is entered facing north or west (a flush wall with an indentation on its side gets
      a probe through it);
    * an explored exit is marked with a block on the doorway floor's corner when
      ``mark_exits`` is on, and every room is written to the coordinate book (``WAYPOINT``
      entries with ``stronghold_room`` attrs), so a later call (or the backtrack skill)
      continues the same tree.

``endgame.stronghold_backtrack``
    Walks back up the tree to the last five-way that still has an unexplored exit and takes
    that exit (one room), so the next ``stronghold_dfs`` call continues from there.

Every room visit publishes ``endgame.room_visited`` (the supervisor's ``endgame.stronghold_search``
depth). Success is the portal room in view: a ``PORTAL_ROOM`` entry is proposed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.observation import Detection, ObsChannel, SubtitleDirection
from rsg.core.outcome import Outcome
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3
from rsg.motor.geometry import feet_block, hit_face
from rsg.motor.primitives.aim import pie_slice
from rsg.motor.sense import Snapshot

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .combat import clear_silverfish
from .common import eat_if_needed, position, propose, require_dimension
from .events import RoomVisited
from .geometry import Exit, ScanRay, angle_between, axis_exits, axis_walls, direction_xz, hidden_room_sides, indentations, point_along, room_center, scan_centroid
from .signals import entries

NAME_DFS = "endgame.stronghold_dfs"
NAME_BACKTRACK = "endgame.stronghold_backtrack"

FRAME_CLS = "block.minecraft.end_portal_frame"
PORTAL_CLS = "block.minecraft.end_portal"
SPAWNER_CLS = "block.minecraft.spawner"
LIBRARY_CLS = "block.minecraft.bookshelf"
BARS_CLS = "block.minecraft.iron_bars"
SILVERFISH_SUBTITLES = ("subtitles.entity.silverfish.ambient", "subtitles.entity.silverfish.step", "subtitles.entity.silverfish.hurt")
LAVA_SUBTITLES = ("subtitles.block.lava.ambient", "subtitles.block.lava.pop")
ROOM_ATTR = "stronghold_room"
MIN_EXIT_WALL_BLOCKS = 1.6
"""An opening closer than this to the room centre is a gap in a partition (prison bars), not an exit."""


# --- the room tree ----------------------------------------------------------------------------------------------


@dataclass
class ExitRec:
    """An exit of a room: its axis yaw, the wall distance from the room centre, its state, the
    room it leads to, and the doorway centre's sideways offset (+ = right of the axis)."""

    yaw: float
    wall_distance: float
    state: str = "open"  # open | explored | parent | dead | skipped
    child: int | None = None
    lateral: float = 0.0

    def as_list(self) -> list[Any]:
        return [round(self.yaw, 1), round(self.wall_distance, 2), self.state, self.child, round(self.lateral, 2)]

    @classmethod
    def from_list(cls, v: list[Any]) -> "ExitRec":
        return cls(float(v[0]), float(v[1]), str(v[2]), None if v[3] is None else int(v[3]), float(v[4]) if len(v) > 4 else 0.0)


@dataclass
class Room:
    room_id: int
    center: Vec3
    parent: int | None
    depth: int
    exits: list[ExitRec] = field(default_factory=list)
    kind: str = "room"  # room | five_way | library | portal_room
    entry_yaw: float | None = None

    @property
    def five_way(self) -> bool:
        return self.kind == "five_way"

    def open_exits(self) -> list[ExitRec]:
        return [e for e in self.exits if e.state == "open"]

    def attrs(self) -> dict[str, Any]:
        return {
            ROOM_ATTR: self.room_id,
            "parent": self.parent,
            "depth": self.depth,
            "kind": self.kind,
            "exits": [e.as_list() for e in self.exits],
            "entry_yaw": self.entry_yaw,
        }


@dataclass
class ScanResult:
    rays: list[ScanRay]
    exits: list[Exit]
    centroid: tuple[float, float]
    detections: list[tuple[Detection, Snapshot]]
    subtitle_yaws: list[float]
    frames_seen: list[float]  # world yaws of frame / portal / spawner detections
    library: bool
    portal_close: bool
    bars_near: bool = False


class StrongholdMap:
    """The room tree of one stronghold, rebuilt from the coordinate book and kept per call."""

    def __init__(self, run: EndgameRun) -> None:
        self.run = run
        self.rooms: dict[int, Room] = {}
        latest: dict[int, CoordEntry] = {}
        for e in entries(run.view, CoordKind.WAYPOINT, Dimension.OVERWORLD):
            rid = e.attrs.get(ROOM_ATTR)
            if not isinstance(rid, int):
                continue
            prev = latest.get(rid)
            if prev is None or (e.stamp.wall, e.entry_id) > (prev.stamp.wall, prev.entry_id):
                latest[rid] = e
        for rid, e in latest.items():
            a = e.attrs
            self.rooms[rid] = Room(
                room_id=rid,
                center=e.pos,
                parent=a.get("parent"),
                depth=int(a.get("depth", 0)),
                exits=[ExitRec.from_list(v) for v in a.get("exits", [])],
                kind=str(a.get("kind", "room")),
                entry_yaw=a.get("entry_yaw"),
            )

    def next_id(self) -> int:
        return max(self.rooms, default=-1) + 1

    def at(self, pos: Vec3, *, radius: float = 3.5) -> Room | None:
        best = None
        for r in self.rooms.values():
            d = r.center.horizontal_distance(pos)
            if d <= radius and abs(r.center.y - pos.y) <= 3.0 and (best is None or d < best[0]):
                best = (d, r)
        return None if best is None else best[1]

    def save(self, room: Room, snap: Snapshot) -> None:
        self.rooms[room.room_id] = room
        propose(self.run, snap, CoordKind.WAYPOINT, room.center, room.attrs())

    def five_way_depth(self, room: Room) -> int:
        """Rooms below the last five-way on the path to ``room``."""
        d = 0
        cur: Room | None = room
        while cur is not None and not cur.five_way and cur.parent is not None:
            d += 1
            cur = self.rooms.get(cur.parent)
        return d

    def path_up(self, room: Room) -> list[Room]:
        out = [room]
        cur = room
        while cur.parent is not None and cur.parent in self.rooms:
            cur = self.rooms[cur.parent]
            out.append(cur)
        return out


# --- scanning and moving -----------------------------------------------------------------------------------------


def cardinal(yaw: float) -> float:
    """The nearest axis direction: stronghold pieces and their doorways are aligned to X and Z."""
    return wrap_degrees(round(wrap_degrees(yaw) / 90.0) * 90.0)


def doorway_offset(scan: ScanResult | None, axis_yaw: float, wall_distance: float) -> float:
    """Sideways offset (blocks, + = to the right of ``axis_yaw``) of the opening's centre on the
    wall plane, from the scan rays that reach through it; 0 without a scan."""
    if scan is None:
        return 0.0
    offs = []
    for r in scan.rays:
        dy = wrap_degrees(r.yaw - axis_yaw)
        if abs(dy) >= 45.0:
            continue
        reach = (r.distance if r.distance is not None else 99.0) * math.cos(math.radians(dy))
        if reach < wall_distance + 1.0:
            continue
        offs.append(-wall_distance * math.tan(math.radians(dy)))
    if not offs:
        return 0.0
    offs.sort()
    return offs[len(offs) // 2]


def _far(run: EndgameRun) -> float:
    """The F3 targeted-block range (a ray reaching nothing is at least this long)."""
    return float(run.mc.facts.num("f3.targeted_block_range"))


def _ray_distance(run: EndgameRun, snap: Snapshot) -> float | None:
    tb, f, pos = snap.targeted_block, snap.facing, snap.position
    if tb is None or f is None or pos is None:
        return None
    hit = hit_face(run.mc.eye(pos), f, tb)
    if hit is None:
        return math.hypot(tb.x + 0.5 - pos.x, tb.z + 0.5 - pos.z)
    t, _ = hit
    return t * math.cos(math.radians(f.pitch))


def _subtitle_yaws(snap: Snapshot) -> list[float]:
    out = []
    f = snap.facing
    for sub in snap.subtitles or ():
        if sub.key in SILVERFISH_SUBTITLES or sub.key in LAVA_SUBTITLES:
            if f is None:
                continue
            off = {SubtitleDirection.LEFT: 90.0, SubtitleDirection.RIGHT: -90.0}.get(sub.direction)
            if off is not None:
                out.append(wrap_degrees(f.yaw + off))
    return out


async def scan_room(run: EndgameRun) -> ScanResult:
    """A full-circle range scan at body height with detections and subtitles recorded."""
    cfg = run.ecfg
    s, pos = await position(run)
    far = _far(run)
    rays: list[ScanRay] = []
    dets: list[tuple[Detection, Snapshot]] = []
    subs: list[float] = []
    n = max(8, int(round(360.0 / cfg.scan_step_deg)))
    base = s.facing.yaw if s.facing else 0.0
    for k in range(n):
        yaw = wrap_degrees(base + k * 360.0 / n)
        r = await run.m.aim.look_to(Facing(yaw, cfg.scan_pitch_deg), tol_deg=1.0, stepping=False)
        snap = await run.snap(F3, ObsChannel.DETECTIONS)
        if not r.ok or snap.facing is None:
            rays.append(ScanRay(yaw, None))
            continue
        d = _ray_distance(run, snap)
        rays.append(ScanRay(snap.facing.yaw, d, snap.targeted_block_id, snap.targeted_block))
        for det in snap.detections or ():
            if det.cls.startswith(("block.minecraft.", "entity.minecraft.silverfish")):
                dets.append((det, snap))
        subs += _subtitle_yaws(snap)
    known = [r for r in rays if r.distance is not None]
    if len(known) < n // 3:
        raise SkillFailure("endgame.room_unreadable", f"{len(known)} of {n} scan rays readable", partial=bool(run.evidence))
    exits = axis_exits(rays, far=far, min_extra=cfg.doorway_min_extra_blocks)
    centroid = scan_centroid((pos.x, pos.z), rays, clip=max(4.0, sorted(r.distance or far for r in rays)[len(rays) // 2] * 1.2))
    frames = [d.world_yaw for d, _ in dets if d.cls in (FRAME_CLS, PORTAL_CLS, SPAWNER_CLS) and d.world_yaw is not None]
    close = any(d.cls in (FRAME_CLS, PORTAL_CLS) and d.distance_est is not None and d.distance_est <= 7.0 for d, _ in dets)
    library = sum(1 for d, _ in dets if d.cls == LIBRARY_CLS and d.distance_est is not None and d.distance_est <= 6.0) >= 3
    bars = sum(1 for d, _ in dets if d.cls == BARS_CLS and d.distance_est is not None and d.distance_est <= 3.0) >= 2
    run.add_evidence([s.f3_evidence(f"room scan at {pos.x:.1f},{pos.y:.1f},{pos.z:.1f}: {len(exits)} exits")])
    return ScanResult(rays, exits, centroid, dets, subs, frames, library, close, bars)


async def walk(run: EndgameRun, x: float, z: float, tol: float = 0.6) -> bool:
    s, pos = await position(run)
    r = run.keep(await run.m.move.walk_to(Vec3(x, pos.y, z), tol))
    if not r.ok and r.reason in ("core.death", "motor.took_damage", "motor.fell"):
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    return r.ok


async def pie_spawner(run: EndgameRun, yaw: float) -> float | None:
    """The Shift+F3 'spawner' slice looking along ``yaw`` (None when the pie chart is unreadable)."""
    await run.m.aim.look_to(Facing(yaw, 0.0), tol_deg=2.0, stepping=False)
    s = await run.snap(ObsChannel.PIE_CHART)
    return pie_slice("spawner")(s)


# --- the search ------------------------------------------------------------------------------------------------


class StrongholdSearch:
    """Depth-first search state for one call (see the module docstring)."""

    def __init__(self, run: EndgameRun) -> None:
        self.run = run
        self.map = StrongholdMap(run)
        self.visited = 0

    async def guard(self) -> None:
        """Between rooms: swing at silverfish in reach; eat when health or hunger is low."""
        run = self.run
        await clear_silverfish(run)
        s = await run.snap()
        if s.health is not None and s.health <= run.risk.retreat_health_hp or (s.hunger is not None and s.hunger <= 14):
            await eat_if_needed(run, below_hunger=17, low_health=run.risk.retreat_health_hp)

    async def _record(self, room: Room) -> None:
        s, pos = await position(self.run)
        self.map.save(room, s)
        self.run.emit(RoomVisited, room_id=room.room_id, parent_id=room.parent, depth=room.depth, depth_below_five_way=self.map.five_way_depth(room), exits=len(room.exits), kind_hint=room.kind, center=(room.center.x, room.center.y, room.center.z))

    async def _centre(self, scan: ScanResult) -> tuple[ScanResult, Vec3, Vec3]:
        """Walk to the midpoint between opposite walls (twice at most); returns (scan, standing
        position, estimated centre)."""
        run = self.run
        far = _far(run)
        for _ in range(2):
            s, pos = await position(run)
            cx, cz = room_center(pos.x, pos.z, axis_walls(scan.rays, far=far))
            if math.hypot(cx - pos.x, cz - pos.z) <= 0.7 or scan.portal_close:
                return scan, pos, Vec3(cx, pos.y, cz)
            await walk(run, cx, cz, tol=0.5)
            scan = await scan_room(run)
        s, pos = await position(run)
        cx, cz = room_center(pos.x, pos.z, axis_walls(scan.rays, far=far))
        return scan, pos, Vec3(cx, pos.y, cz)

    def _exits_from(self, scan: ScanResult, at: Vec3, centre: Vec3) -> list[ExitRec]:
        out = []
        for ex in scan.exits:
            axis = cardinal(ex.yaw)
            dx, dz = direction_xz(axis)
            rx, rz = direction_xz(wrap_degrees(axis - 90.0))
            shift_along = (at.x - centre.x) * dx + (at.z - centre.z) * dz
            shift_side = (at.x - centre.x) * rx + (at.z - centre.z) * rz
            lat = doorway_offset(scan, axis, ex.wall_distance) + shift_side
            wall = ex.wall_distance + shift_along
            if wall < MIN_EXIT_WALL_BLOCKS:
                continue  # a gap in a partition right at the centre (bars), not a doorway
            out.append(ExitRec(axis, wall, "open", None, lat))
        return out

    async def read_room(self, *, parent: Room | None, entry_yaw: float | None) -> tuple[Room, ScanResult]:
        """Scan, settle between the walls, rescan; rooms split by iron bars are also scanned from
        both sides of the bars. Returns the (new or known) room."""
        run = self.run
        scan = await scan_room(run)
        scan, pos, centre = await self._centre(scan)
        known = self.map.at(centre)
        if known is not None:
            return known, scan
        found = self._exits_from(scan, pos, centre)
        if scan.bars_near and not scan.portal_close:
            walls = axis_walls(scan.rays, far=_far(run))
            for axis, w in walls.items():
                if w < 2.5:
                    continue
                px, pz = point_along(centre.x, centre.z, axis, min(2.5, w - 1.0))
                if await walk(run, px, pz, tol=0.5):
                    extra = await scan_room(run)
                    s2, p2 = await position(run)
                    found += self._exits_from(extra, p2, centre)
                    scan.frames_seen.extend(extra.frames_seen)
                    scan.subtitle_yaws.extend(extra.subtitle_yaws)
                    scan.portal_close = scan.portal_close or extra.portal_close
            await walk(run, centre.x, centre.z, tol=0.6)
        depth = 0 if parent is None else parent.depth + 1
        room = Room(self.map.next_id(), centre, None if parent is None else parent.room_id, depth, entry_yaw=entry_yaw)
        back = None if entry_yaw is None else cardinal(wrap_degrees(entry_yaw + 180.0))
        for ex in found:
            if any(angle_between(e.yaw, ex.yaw) < 1.0 for e in room.exits):
                continue  # seen from two scan points
            if back is not None and angle_between(ex.yaw, back) < 1.0:
                ex.state = "parent"
                ex.child = parent.room_id if parent is not None else None
            room.exits.append(ex)
        if back is not None and not any(e.state == "parent" for e in room.exits):
            room.exits.append(ExitRec(back, 4.0, "parent", parent.room_id if parent is not None else None))
        if scan.library:
            room.kind = "library"
            for e in room.exits:
                if e.state == "open":
                    e.state = "dead"
        elif scan.portal_close:
            room.kind = "portal_room"
        elif len(room.exits) >= 3:
            room.kind = "five_way"
        if room.five_way and entry_yaw is not None:
            notches = indentations(scan.rays)
            for wall_yaw in hidden_room_sides(entry_yaw, scan.exits, notches):
                if await self._probe_hidden(wall_yaw, scan):
                    room.exits.append(ExitRec(wall_yaw, min(r.distance or 4.0 for r in scan.rays if angle_between(r.yaw, wall_yaw) <= 10.0), "open"))
        self.visited += 1
        await self._record(room)
        return room, scan

    async def _probe_hidden(self, wall_yaw: float, scan: ScanResult) -> bool:
        """Break a 1x2 hole into a flush wall the hidden-room rule points at; True when air is behind."""
        run = self.run
        s, pos = await position(run)
        near = [r for r in scan.rays if r.hit is not None and angle_between(r.yaw, wall_yaw) <= 10.0]
        if not near:
            return False
        wall = min(near, key=lambda r: angle_between(r.yaw, wall_yaw)).hit
        assert wall is not None
        stand = point_along(pos.x, pos.z, wall_yaw, max(0.0, (near[0].distance or 2.0) - 1.6))
        await walk(run, stand[0], stand[1], tol=0.5)
        feet = feet_block((await position(run))[1])
        cell = BlockPos(wall.x, feet.y, wall.z)
        for c in (cell, cell.offset(0, 1, 0)):
            r = run.keep(await run.m.blocks.break_target(c))
            if not r.ok:
                return False
        behind = BlockPos(wall.x + round(math.cos(math.radians(wall_yaw + 90.0))), feet.y, wall.z + round(math.sin(math.radians(wall_yaw + 90.0))))
        pr = await run.m.blocks.probe(behind)
        return pr.state.value == "empty"

    def _score(self, room: Room, ex: ExitRec, scan: ScanResult | None) -> float:
        score = 0.0
        if scan is not None:
            if any(angle_between(ex.yaw, y) <= 35.0 for y in scan.frames_seen):
                score += 100.0
            if any(angle_between(ex.yaw, y) <= 60.0 for y in scan.subtitle_yaws):
                score += 5.0
        if room.entry_yaw is not None and angle_between(ex.yaw, room.entry_yaw) <= 30.0:
            score += 1.0
        return score

    async def _order(self, room: Room, scan: ScanResult | None) -> list[ExitRec]:
        opts = room.open_exits()
        scored = sorted(opts, key=lambda e: (-self._score(room, e, scan), e.yaw))
        if self.run.ecfg.use_pie_chart and len(scored) >= 2 and self._score(room, scored[0], scan) == self._score(room, scored[1], scan):
            readings = []
            for e in scored:
                v = await pie_spawner(self.run, e.yaw)
                readings.append((-(v or 0.0), scored.index(e), e))
            scored = [e for _, _, e in sorted(readings, key=lambda t: (t[0], t[1]))]
        return scored

    async def _mark(self, room: Room, ex: ExitRec) -> None:
        """Place a marker block on the doorway floor's corner (never in the walking line)."""
        run = self.run
        if not run.ecfg.mark_exits:
            return
        item = None
        s = await run.snap()
        for b in run.cfg.building_blocks:
            if s.hotbar_index_of(b, any_variant=True) is not None:
                item = b
                break
        if item is None:
            return
        s, pos = await position(run)
        feet = feet_block(pos)
        side = wrap_degrees(ex.yaw + 90.0)
        px, pz = point_along(room.center.x, room.center.z, wrap_degrees(ex.yaw - 90.0), ex.lateral)
        px, pz = point_along(px, pz, ex.yaw, max(1.0, ex.wall_distance - 1.0))
        cx, cz = point_along(px, pz, side, 2.0)
        cell = BlockPos(math.floor(cx), feet.y, math.floor(cz))
        from rsg.motor.geometry import BlockFace, Face

        r = await run.m.blocks.place_on(BlockFace(cell.offset(0, -1, 0), Face.UP), item)
        if r.ok:
            run.keep(r)

    async def _cross(self, room: Room, ex: ExitRec) -> None:
        """From the room centre: line up with the doorway's centre, then walk straight through."""
        run = self.run
        axis = cardinal(ex.yaw)
        ax, az = point_along(room.center.x, room.center.z, wrap_degrees(axis - 90.0), ex.lateral)
        await walk(run, ax, az, tol=0.4)
        bx, bz = point_along(ax, az, axis, ex.wall_distance + 1.2)
        await walk(run, bx, bz, tol=0.5)

    async def go_through(self, room: Room, ex: ExitRec, scan: ScanResult | None = None) -> tuple[Room, ScanResult]:
        """Walk through ``ex`` into the next room and read it."""
        run = self.run
        await walk(run, room.center.x, room.center.z, tol=1.0)
        await self._mark(room, ex)
        await self._cross(room, ex)
        s, pos = await position(run)
        dx, dz = point_along(pos.x, pos.z, cardinal(ex.yaw), max(2.5, ex.wall_distance))
        await walk(run, dx, dz, tol=1.0)
        child, child_scan = await self.read_room(parent=room, entry_yaw=cardinal(ex.yaw))
        ex.state = "explored"
        ex.child = child.room_id
        await self._record(room)
        return child, child_scan

    async def go_up(self, room: Room) -> Room | None:
        """Walk back into the parent room through the doorway the room was entered by."""
        run = self.run
        if room.parent is None or room.parent not in self.map.rooms:
            return None
        parent = self.map.rooms[room.parent]
        back = next((e for e in room.exits if e.state == "parent"), None)
        await walk(run, room.center.x, room.center.z, tol=1.0)
        if back is not None:
            await self._cross(room, back)
        await walk(run, parent.center.x, parent.center.z, tol=0.8)
        return parent

    async def dfs(self, room: Room, scan: ScanResult | None, max_rooms: int) -> Room | None:
        """Search below ``room``; returns the portal room, or None when the subtree is exhausted."""
        cfg = self.run.ecfg
        stack: list[tuple[Room, ScanResult | None]] = [(room, scan)]
        cur, cur_scan = room, scan
        while self.visited <= max_rooms:
            if cur.kind == "portal_room":
                return cur
            nxt = None
            if cur.depth < cfg.dfs_max_depth and cur.kind != "library":
                order = await self._order(cur, cur_scan)
                nxt = order[0] if order else None
            if nxt is None:
                # dead end, library or depth limit: back up
                if cur.depth >= cfg.dfs_max_depth:
                    self.run.note(f"depth limit at room {cur.room_id}")
                for e in cur.open_exits():
                    e.state = "skipped" if cur.depth >= cfg.dfs_max_depth else e.state
                await self._record(cur)
                if len(stack) <= 1:
                    return None
                stack.pop()
                parent = await self.go_up(cur)
                if parent is None:
                    return None
                cur, cur_scan = parent, None
                continue
            child, child_scan = await self.go_through(cur, nxt, cur_scan)
            await self.guard()
            if child.kind == "portal_room":
                return child
            stack.append((child, child_scan))
            cur, cur_scan = child, child_scan
        return None


# --- endgame.stronghold_dfs --------------------------------------------------------------------------------------


class DfsParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_depth: int | None = Field(None, ge=1, le=40)
    max_rooms: int | None = Field(None, ge=1, le=200)


async def _enter_portal_room(run: EndgameRun, room: Room, search: StrongholdSearch) -> Room:
    """The frames were seen from ``room``: when they are not in this room, take the exit toward
    them so the search ends inside the portal room."""
    scan = await scan_room(run)
    frames = [d for d, _ in scan.detections if d.cls in (FRAME_CLS, PORTAL_CLS) and d.world_yaw is not None]
    frames_yaws = [d.world_yaw for d in frames if d.world_yaw is not None]
    near = any(d.distance_est is not None and d.distance_est <= 4.5 for d in frames)
    if near or not frames_yaws:
        return room
    yaw = sorted(frames_yaws)[len(frames_yaws) // 2]
    ex = min((e for e in room.exits if e.state in ("open", "skipped", "explored")), key=lambda e: angle_between(e.yaw, yaw), default=None)
    if ex is not None and angle_between(ex.yaw, yaw) <= 60.0:
        child, _ = await search.go_through(room, ex, None)
    else:
        # the doorway reads short (the portal room's floor is raised): walk toward the frames
        # along the axis, through the middle of the wall's opening
        axis = cardinal(yaw)
        walls = axis_walls(scan.rays, far=_far(run))
        w = walls.get(axis, 3.5)
        ex = ExitRec(axis, w, "open", None, doorway_offset(scan, axis, w))
        room.exits.append(ex)
        await search._cross(room, ex)
        s, pos = await position(run)
        dist = sorted(d.distance_est for d in frames if d.distance_est is not None)
        ahead = max(1.0, (dist[len(dist) // 2] if dist else 4.0) - w - 2.5)
        tx, tz = point_along(pos.x, pos.z, axis, ahead)
        await walk(run, tx, tz, tol=0.8)
        child, _ = await search.read_room(parent=room, entry_yaw=axis)
        ex.state, ex.child = "explored", child.room_id
        await search._record(room)
    child.kind = "portal_room"
    await search._record(child)
    return child


async def _finish_portal_room(run: EndgameRun, room: Room, search: StrongholdSearch) -> Outcome:
    room = await _enter_portal_room(run, room, search)
    s, pos = await position(run, ObsChannel.DETECTIONS)
    frames = [d for d in s.detections_of(FRAME_CLS)]
    propose(run, s, CoordKind.PORTAL_ROOM, Vec3(room.center.x, room.center.y, room.center.z), {"room_id": room.room_id, "depth": room.depth, "frames_seen": len(frames)})
    run.add_evidence([s.detection_evidence(f"{len(frames)} end portal frames in view") or s.f3_evidence("portal room")])
    run.data.update({"portal_room": (room.center.x, room.center.y, room.center.z), "depth": room.depth, "rooms_visited": search.visited})
    return run.succeeded(f"portal room at depth {room.depth} after {search.visited} rooms")


async def _dfs(run: EndgameRun, p: DfsParams) -> Outcome:
    cfg = run.ecfg
    if p.max_depth is not None:
        run.ecfg = cfg.model_copy(update={"dfs_max_depth": p.max_depth})
    await require_dimension(run, Dimension.OVERWORLD)
    search = StrongholdSearch(run)
    s, pos = await position(run)
    room = search.map.at(pos)
    if room is None:
        room, scan = await search.read_room(parent=None, entry_yaw=None)
    else:
        scan = await scan_room(run)
    found = await search.dfs(room, scan, p.max_rooms or cfg.max_rooms_visited)
    if found is not None:
        return await _finish_portal_room(run, found, search)
    raise SkillFailure("endgame.dfs_exhausted", f"{search.visited} rooms searched within depth {run.ecfg.dfs_max_depth}", partial=bool(run.evidence))


STRONGHOLD_DFS = EndgameSkill(
    endgame_spec(
        NAME_DFS,
        "Depth-first search of the stronghold rooms (depth limit 10, five-ways first, libraries skipped) to the portal room",
        DfsParams,
        12000,
        36000,
        phases=("stronghold",),
        milestones=("stronghold.portal_room",),
    ),
    _dfs,
)


# --- endgame.stronghold_backtrack --------------------------------------------------------------------------------


async def _backtrack(run: EndgameRun, p: Any) -> Outcome:
    await require_dimension(run, Dimension.OVERWORLD)
    search = StrongholdSearch(run)
    s, pos = await position(run)
    room = search.map.at(pos)
    if room is None:
        if not search.map.rooms:
            raise SkillFailure("endgame.no_backtrack", "no stronghold rooms recorded")
        room = max(search.map.rooms.values(), key=lambda r: r.depth)
    # close the current branch, then walk up to the last five-way with an open exit
    target = None
    for r in search.map.path_up(room)[1:]:
        if r.open_exits():
            target = r
            break
    if target is None:
        raise SkillFailure("endgame.no_backtrack", "no ancestor room has an unexplored exit")
    cur = room
    while cur.room_id != target.room_id:
        for e in cur.open_exits():
            e.state = "skipped"
        await search._record(cur)
        nxt = await search.go_up(cur)
        if nxt is None:
            raise SkillFailure("endgame.no_backtrack", "lost the way back up the tree", partial=bool(run.evidence))
        cur = nxt
    order = await search._order(cur, None)
    if not order:
        raise SkillFailure("endgame.no_backtrack", "the five-way has no open exit left", partial=bool(run.evidence))
    child, _scan = await search.go_through(cur, order[0], None)
    run.data.update({"five_way": cur.room_id, "entered": child.room_id, "depth": child.depth})
    if child.kind == "portal_room":
        return await _finish_portal_room(run, child, search)
    return run.succeeded(f"back at room {cur.room_id}; took its next exit into room {child.room_id} (depth {child.depth})")


STRONGHOLD_BACKTRACK = EndgameSkill(
    endgame_spec(
        NAME_BACKTRACK,
        "Return to the last five-way with an unexplored exit and take that exit",
        None,
        4000,
        12000,
        phases=("stronghold",),
    ),
    _backtrack,
)

__all__ = [
    "STRONGHOLD_BACKTRACK",
    "STRONGHOLD_DFS",
    "DfsParams",
    "ExitRec",
    "Room",
    "StrongholdMap",
    "StrongholdSearch",
    "scan_room",
]
