"""Coverage-aware reading of the HAZARDS channel: what is verified clear, what is only unseen.

The pixel body's hazard reading looks at ONE view: it carries a coverage (the visible,
unobstructed part of the frame that was checked, see
:mod:`rsg.perception.vision.coverage`) and is never "complete" (:attr:`Snapshot.hazards_known`
stays False). A state / sim body reading without a coverage vouches for its whole range and
keeps the old meaning. This module turns either into the answers the primitives need:

* **Evidence** (:func:`lava_evidence`): every lava sighting at any confidence, placed on the
  ground with the F3 facing and position of the SAME frame (exact, unlike the one-frame-old
  view hints), plus lava remembered from earlier views of this motor context. Lava seen
  without a ground point (particles, lava above the one-block plane's horizon) is
  ``lava_unlocated``: it is never "far", it only cannot be placed.
* **Verification** (:func:`lava_check`): the block columns within a radius of the feet that
  the current view or a recent one (:class:`HazardMemory`) verified free of lava. A column is
  verified when at least two of five points of its floor surface (at the feet level: the
  centre and four points near the corners) fall in the coverage. Columns behind / beside the
  player are UNKNOWN until a view has covered them; the feet column is the player's own. (A lava surface raised by a block or sunk into a pit
  in that column lies on the lines of sight to those points.)
* **Support** (:func:`path_supported`): the colour cues cannot see drops. Where the reading
  does not check ``drop``, a walking path counts as edge-free only over floor columns the F3
  ground probe (the targeted block while pitched down) has confirmed at most the
  voluntary-drop limit below the feet.
* **Survey** (:func:`survey_lava`): when a decision needs an area the views so far do not
  cover (a flammable placement within reach, the start of a walk or a bridge), turn the camera
  to the directions that would cover the unverified columns (greedy, at most
  ``config.hazard_survey_max_looks`` looks), then decide. It never moves the player.

:class:`HazardMemory` lives on the :class:`~rsg.motor.context.MotorContext` (one skill call)
and is fed by every :meth:`MotorContext.snap`. Entries expire after
``config.hazard_memory_ticks`` game ticks (the world does not advance while paused) and are
keyed to the feet level they were seen from.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable

import numpy as np

from rsg.core.observation import HazardKind, ObsChannel
from rsg.core.units import Facing, Vec3, wrap_degrees, yaw_to

from .sense import Snapshot

if TYPE_CHECKING:  # pragma: no cover
    from .context import MotorContext

Column = tuple[int, int]

LAVA_KINDS: tuple[HazardKind, ...] = (HazardKind.LAVA,)


def _now(snap: Snapshot) -> float:
    st = snap.stamp
    return float(st.tick) if st.tick is not None else float(st.wall) * 20.0


def _feet_y(pos: Vec3) -> int:
    return math.floor(pos.y + 1e-3)


def _gap(col: Column, p: Vec3) -> float:
    gx = max(col[0] - p.x, 0.0, p.x - (col[0] + 1))
    gz = max(col[1] - p.z, 0.0, p.z - (col[1] + 1))
    return math.hypot(gx, gz)


def columns_within(feet: Vec3, radius: float, *, sector: tuple[float, float] | None = None) -> list[Column]:
    """Columns whose horizontal gap to ``feet`` is at most ``radius`` (the feet column excluded).

    ``sector=(yaw, half_angle)`` keeps the columns whose centre bearing from the feet lies
    within ``half_angle`` of ``yaw`` (a column touching the feet column is always kept when it
    overlaps the sector at all: its bearing is taken from its nearest point too).
    """
    fx, fz = math.floor(feet.x), math.floor(feet.z)
    r = int(math.ceil(radius)) + 1
    out: list[Column] = []
    for x in range(fx - r, fx + r + 1):
        for z in range(fz - r, fz + r + 1):
            if (x, z) == (fx, fz) or _gap((x, z), feet) > radius:
                continue
            if sector is not None:
                yaw, half = sector
                near = Vec3(min(max(feet.x, x), x + 1), feet.y, min(max(feet.z, z), z + 1))
                bearings = [yaw_to(feet, Vec3(x + 0.5, feet.y, z + 0.5))]
                if math.hypot(near.x - feet.x, near.z - feet.z) > 1e-6:
                    bearings.append(yaw_to(feet, near))
                if all(abs(wrap_degrees(b - yaw)) > half for b in bearings):
                    continue
            out.append((x, z))
    return out


def corridor_columns(pos: Vec3, heading_yaw: float, length: float, half_width: float) -> list[Column]:
    """Columns a hitbox of ``half_width`` sweeps moving ``length`` blocks along ``heading_yaw``
    from ``pos`` (the feet column excluded)."""
    y = math.radians(heading_yaw)
    fx, fz = -math.sin(y), math.cos(y)
    lx, lz = math.cos(y), math.sin(y)
    out: dict[Column, None] = {}
    steps = max(1, int(math.ceil(length / 0.25)))
    for i in range(steps + 1):
        d = min(length, i * 0.25)
        for side in (-half_width, 0.0, half_width):
            out[(math.floor(pos.x + fx * d + lx * side), math.floor(pos.z + fz * d + lz * side))] = None
    out.pop((math.floor(pos.x), math.floor(pos.z)), None)
    return list(out)


_COLUMN_SAMPLES = ((0.0, 0.0), (-0.3, -0.3), (-0.3, 0.3), (0.3, -0.3), (0.3, 0.3))
COLUMN_MIN_SEEN = 2  # sample points of a column that must fall in the coverage


def _column_points(cols: Iterable[Column], level: int) -> np.ndarray:
    """Five points per column on its floor surface at the feet level: the centre and four points
    0.3 in from the corners. Lava raised by a block (a ledge) or sunk into a pit in that column
    lies on the lines of sight to these points, so seeing them is seeing whatever surface the
    column shows there."""
    pts = [(x + 0.5 + dx, float(level), z + 0.5 + dz) for x, z in cols for dx, dz in _COLUMN_SAMPLES]
    return np.asarray(pts, dtype=np.float64).reshape(-1, 3)


def columns_seen(cov: Any, eye: Vec3, facing: Facing, cols: list[Column], level: int) -> np.ndarray:
    """Per column: at least ``COLUMN_MIN_SEEN`` of its sample points are in the coverage (a lava
    surface filling the column then shows at least that patch, far above the detectors' minimum
    region size within the coverage range)."""
    if not cols:
        return np.zeros(0, bool)
    hits = cov.sees_many(eye, facing, _column_points(cols, level)).reshape(len(cols), len(_COLUMN_SAMPLES))
    return hits.sum(axis=1) >= COLUMN_MIN_SEEN


@dataclass
class HazardView:
    """One snapshot's hazards in world terms (cached on the snapshot)."""

    complete: bool  # the reading vouches for the whole surroundings (no coverage)
    coverage: Any | None  # the verified part of the view (at the confidence floor), else None
    eye: Vec3 | None
    facing: Facing | None
    lava: list[Vec3] = field(default_factory=list)  # located lava evidence from this snapshot
    lava_unlocated: bool = False  # lava seen that could not be placed on the ground
    remember: list[Vec3] = field(default_factory=list)  # the located points that are real ground points (not "at the feet" stand-ins)


def eye_height(mc: "MotorContext") -> float:
    return mc.facts.eye_height_for(mc.sneak_held)


def hazard_view(mc: "MotorContext", snap: Snapshot) -> HazardView:
    cached = getattr(snap, "_hazard_view", None)
    if isinstance(cached, HazardView):
        return cached
    src = getattr(snap, "hazard_source", None)
    if src is not None:
        # motor fast path: the hazard reading belongs to an earlier full frame; its coverage is
        # geometry of THAT view (eye and facing from that frame's F3), never of this fresher one
        v = hazard_view(mc, src)
        try:
            setattr(snap, "_hazard_view", v)
        except AttributeError:  # pragma: no cover - a frozen snapshot type
            pass
        return v
    pos, facing = snap.position, snap.facing
    eh = eye_height(mc)
    eye = Vec3(pos.x, pos.y + eh, pos.z) if pos is not None else None
    v = HazardView(complete=snap.hazards_known, coverage=snap.hazard_coverage, eye=eye, facing=facing)
    for h in snap.hazard_items(HazardKind.LAVA):
        if h.position is not None:
            v.lava.append(h.position)
            v.remember.append(h.position)
        elif snap.raw_hazard_coverage is None:
            v.lava_unlocated = True  # no pixels to place it with: never "far"
    raw = snap.raw_hazard_coverage
    if raw is not None:
        for reg in getattr(raw, "regions", ()):
            if reg.kind is not HazardKind.LAVA:
                continue
            p = raw.locate(reg, eye, facing, eh) if (eye is not None and facing is not None) else None
            if p is None:
                v.lava_unlocated = True
            else:
                v.lava.append(p)
                if not reg.touches_bottom:
                    v.remember.append(p)
    try:
        setattr(snap, "_hazard_view", v)
    except AttributeError:  # pragma: no cover - a frozen snapshot type
        pass
    return v


GROUND_PLANTS: frozenset[str] = frozenset(
    f"minecraft:{n}"
    for n in (
        "grass", "fern", "dead_bush", "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip",
        "orange_tulip", "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley", "wither_rose",
        "oak_sapling", "spruce_sapling", "birch_sapling", "jungle_sapling", "acacia_sapling", "dark_oak_sapling",
        "brown_mushroom", "red_mushroom", "sweet_berry_bush", "snow",
        # two-block plants: the lower half stands on the floor (proof as above) and is walked
        # through; the upper half sits a level higher and never proves a floor the feet can use
        "tall_grass", "large_fern", "sunflower", "lilac", "rose_bush", "peony", "sugar_cane",
    )
)
"""One-block plants and snow layers: they only stand on a block directly below them, so the F3
ground probe that hits one confirms the floor one block lower. Micro-bench T1 2026-10-06: in
forests and plains the walking probe mostly hit grass / flowers at the feet level, so the floor
was never confirmed and every walk sneaked (about 1.1 blocks/s instead of 4.3)."""


def _fluid_ray_ends_at(f3: Any, block: Any) -> bool:
    """F3's "Targeted Fluid" ray (fluids included) ended at ``block`` holding no fluid: nothing
    fluid lay between the eye and that block. An unread fluid line proves nothing."""
    tf = getattr(f3, "targeted_fluid", None)
    tid = getattr(f3, "targeted_fluid_id", None)
    if tf is None or tid is None or tid not in ("minecraft:empty", "empty"):
        return False
    return (tf.x, tf.y, tf.z) == (block.x, block.y, block.z)


def supported_floor_y(y: int, block_id: str | None) -> int | None:
    """The floor level a targeted block at height ``y`` proves: the block itself, or the block
    under a one-block plant / snow layer (any other block proves its own level)."""
    if block_id in GROUND_PLANTS:
        return y - 1
    return y


class HazardMemory:
    """Columns recent views verified free of lava, floor columns the F3 probe confirmed, and
    lava seen (all in world blocks, keyed to the feet level they were seen from)."""

    def __init__(self) -> None:
        self.clear: dict[tuple[int, int, int], tuple[float, frozenset[HazardKind]]] = {}  # (x, level, z) -> (t, kinds)
        self.floor: dict[Column, tuple[int, float]] = {}  # (x, z) -> (floor block y, t)
        self.lava: dict[tuple[int, int, int], tuple[Vec3, float]] = {}
        # gait (continuous walking, 2026-10-06): columns the F3 probe showed deeper than the
        # voluntary-drop limit (a CONFIRMED edge: the sneak latch keys on these, not on the
        # unknown), and columns whose surface the probe found to be water (walks stop before them)
        self.drops: dict[Column, tuple[int, float]] = {}  # (x, z) -> (floor block y or level - 99, t)
        self.water: dict[Column, tuple[int, float]] = {}  # (x, z) -> (water block y, t)
        # drop columns whose floor the F3 probe reached through air (the fluid ray ended on the same
        # block: no water or lava on it): a landing a healthy player may drop onto (walk_drop_healthy_blocks)
        self.deep_clear: dict[Column, tuple[int, float]] = {}  # (x, z) -> (floor block y, t)
        self._last_source: Any = None  # the last fast-path slow observation folded in (each is folded once)
        # lava cells the F3 fluid line read (exact, unlike a pixel reading's raised-plane estimates): (x, y, z) -> t
        self.lava_read: dict[tuple[int, int, int], float] = {}

    def observe(self, mc: "MotorContext", snap: Snapshot) -> None:
        """Fold one snapshot in (idempotent per snapshot)."""
        if getattr(snap, "_hazard_memory", None) is self:
            return
        try:
            setattr(snap, "_hazard_memory", self)
        except AttributeError:  # pragma: no cover - a frozen snapshot type
            pass
        pos = snap.position
        if pos is None:
            return
        now = _now(snap)
        level = _feet_y(pos)
        f3 = snap.f3
        # floor trail: the F3 ground probe while pitched down, and the column the player stands in
        limit = mc.risk.max_voluntary_drop_blocks
        feet_col = (math.floor(pos.x), math.floor(pos.z))
        prev = self.floor.get(feet_col)
        half = float(getattr(getattr(mc, "facts", None), "player_width", 0.6) or 0.6) / 2.0
        inside = all(
            (math.floor(pos.x + sx), math.floor(pos.z + sz)) == feet_col for sx in (-half, half) for sz in (-half, half)
        )
        # the centre column proves floor only while the whole hitbox stands over it: on a rim the
        # support may be the neighbour's while the centre hangs over a hole (live T1 2026-10-06
        # trial 07: a cave opening read as floor, the next move walked into it, a 7-block fall)
        if inside and (prev is None or prev[0] >= level - 1 or not self._fresh(prev[1], now, getattr(mc.config, "hazard_memory_ticks", 200))):
            # the column under the centre normally holds the floor the feet stand on; a sneak on an
            # edge holds the centre over the next, lower column: never overwrite what the probe saw there
            self.floor[feet_col] = (level - 1, now)
        if f3 is not None and f3.targeted_block is not None:
            # a block read on F3 fills its cell: no lava there any more (a cast frame cell, a filled pit). Remembered
            # lava was never corrected by a later verified reading (DEBT P1-7): a scooped reservoir or a cast cell
            # kept refusing walks as motor.lava_ahead (a hard stop) for the memory's whole TTL
            self.lava.pop((f3.targeted_block.x, f3.targeted_block.y, f3.targeted_block.z), None)
        if f3 is not None and f3.facing is not None and f3.facing.pitch >= 10.0 and f3.targeted_block is not None:
            tb = f3.targeted_block
            fy = supported_floor_y(tb.y, f3.targeted_block_id)
            if fy is not None and level - 1 - limit <= fy <= level:  # level: a 1-high step up (walked with a jump)
                self.floor[(tb.x, tb.z)] = (fy, now)
                self.drops.pop((tb.x, tb.z), None)
                if _fluid_ray_ends_at(f3, tb):
                    # F3's fluid ray (fluids included) stopped at the same block with no fluid: the
                    # crosshair reached this floor top through air, so no lava stands in that column
                    # at the walking level. Live W1 2026-10-06: at 854x480 pt and GUI 3 the overlays
                    # leave ~4 % of a frame to the hazard detector and 77 % of walk cycles sneaked
                    # for "lava unverified" columns the walking probe had already reached.
                    self.lava.pop((tb.x, tb.y + 1, tb.z), None)  # the cell the ray came down through
                    key = (tb.x, level, tb.z)
                    old = self.clear.get(key)
                    kinds = frozenset(LAVA_KINDS) | (old[1] if old is not None and self._fresh(old[0], now, getattr(mc.config, "hazard_memory_ticks", 200)) else frozenset())
                    self.clear[key] = (now, kinds)
            elif fy is not None and fy < level - 1 - limit:
                self.drops[(tb.x, tb.z)] = (fy, now)
                self.floor.pop((tb.x, tb.z), None)
                if _fluid_ray_ends_at(f3, tb):
                    self.deep_clear[(tb.x, tb.z)] = (fy, now)
                else:
                    self.deep_clear.pop((tb.x, tb.z), None)
        tf = getattr(snap, "targeted_fluid", None)
        c = getattr(f3, "targeted_fluid", None)
        if f3 is not None and f3.facing is not None and c is not None:
            # the F3 fluid ray proves no fluid along its path before the cell it names (lava, water or a block)
            self._forget_ray_phantoms(mc, pos, f3.facing, c)
            if tf is not None and "lava" in tf[1]:
                self.lava_read[(c.x, c.y, c.z)] = now
            else:
                self.lava_read.pop((c.x, c.y, c.z), None)
        if f3 is not None and f3.facing is not None and f3.facing.pitch >= 10.0 and tf is not None and "water" in tf[1] and tf[0].y <= level:
            self.water[(tf[0].x, tf[0].z)] = (tf[0].y, now)
            self.floor.pop((tf[0].x, tf[0].z), None)  # a pond floor under the water is not walking ground
            self.deep_clear.pop((tf[0].x, tf[0].z), None)
        src = getattr(snap, "hazard_source", None)
        if src is not None:
            # motor fast path: the hazard reading is the slow observation's; fold it once, at ITS
            # tick and pose (re-folding it with every fast frame would refresh the TTL of old views)
            if self._last_source is not snap.obs.hazard_source:
                self._last_source = snap.obs.hazard_source
                self.observe(mc, src)
            return
        v = hazard_view(mc, snap)
        if v.complete:
            return  # a whole-range reading needs no memory
        for p in v.remember:
            self.lava[(math.floor(p.x), math.floor(p.y), math.floor(p.z))] = (p, now)
        cov = v.coverage
        if cov is None or v.eye is None or v.facing is None:
            return
        radius = mc.config.hazard_memory_radius
        cols = columns_within(pos, radius)
        if not cols:
            return
        seen = columns_seen(cov, v.eye, v.facing, cols, level)
        kinds = frozenset(cov.kinds)
        lava_cols = {(math.floor(p.x), math.floor(p.z)) for p in v.lava}
        for col, ok in zip(cols, seen):
            if ok and col not in lava_cols:
                self.clear[(col[0], level, col[1])] = (now, kinds)
                if HazardKind.LAVA in kinds:
                    # the levels a clear column covers (LEVEL_SLACK): a pool one block down, the feet level, and the
                    # pixel detector's raised plane one block up, where its lava positions land
                    for y in (level - 1, level, level + 1):
                        self.lava.pop((col[0], y, col[1]), None)

    def _forget_ray_phantoms(self, mc: "MotorContext", feet: Vec3, facing: Any, cell: Any) -> None:
        """The F3 fluid ray (fluids included) stops at ``cell`` (lava, water or a block): no lava lies on it before
        that. Remembered lava there is a pixel estimate on the raised plane, far nearer than a pool below the feet
        (live S2 2026-10-09), and is forgotten."""
        try:
            eye = mc.eye(feet)
        except Exception:  # noqa: BLE001 - no eye model: nothing is forgotten
            return
        yaw, pitch = math.radians(facing.yaw), math.radians(facing.pitch)
        d = (-math.sin(yaw) * math.cos(pitch), -math.sin(pitch), math.cos(yaw) * math.cos(pitch))
        hit = math.dist((eye.x, eye.y, eye.z), (cell.x + 0.5, cell.y + 0.5, cell.z + 0.5))
        for key, (p, _t) in list(self.lava.items()):
            if key == (cell.x, cell.y, cell.z):
                continue
            v = (p.x - eye.x, p.y - eye.y, p.z - eye.z)
            along = v[0] * d[0] + v[1] * d[1] + v[2] * d[2]
            if 0.0 < along < hit - 0.75:
                off = math.sqrt(max(0.0, v[0] ** 2 + v[1] ** 2 + v[2] ** 2 - along * along))
                if off <= 1.0:
                    self.lava.pop(key, None)

    def phantom(self, eye: Vec3, p: Vec3, now: float, ttl: float, *, cone_deg: float = 15.0) -> bool:
        """``p`` (a pixel reading's lava position) is a raised-plane estimate of lava the F3 line read farther along
        the same bearing and lower: the estimate is a lower bound of that lava's distance, not lava at ``p``."""
        dp = math.hypot(p.x - eye.x, p.z - eye.z)
        bp = math.degrees(math.atan2(-(p.x - eye.x), p.z - eye.z))
        for (x, y, z), t in self.lava_read.items():
            if not self._fresh(t, now, ttl) or y + 0.9 > p.y + 1e-6:
                continue
            cx, cz = x + 0.5, z + 0.5
            if math.hypot(cx - eye.x, cz - eye.z) <= dp + 0.5:
                continue
            bv = math.degrees(math.atan2(-(cx - eye.x), cz - eye.z))
            if abs(wrap_degrees(bv - bp)) <= cone_deg:
                return True
        return False

    def lava_read_near(self, feet: Vec3, margin: float, now: float, ttl: float) -> list[Vec3]:
        """Lava cells the F3 line read whose horizontal gap to the feet is within ``margin`` (a few blocks up or down)."""
        out = []
        for (x, y, z), t in self.lava_read.items():
            if not self._fresh(t, now, ttl) or not (feet.y - 4.0 <= y <= feet.y + 3.0):
                continue
            if math.hypot(max(x - feet.x, 0.0, feet.x - (x + 1)), max(z - feet.z, 0.0, feet.z - (z + 1))) <= margin:
                out.append(Vec3(x + 0.5, y + 0.9, z + 0.5))
        return out

    def _fresh(self, t: float, now: float, ttl: float) -> bool:
        return now - t <= ttl

    LEVEL_SLACK = 1
    """A column seen clear from one feet level also counts one level up or down. Lava one block
    above the sampled floor would cover the sample points (the detector reports it and the
    region is a hole in the coverage), and lava one block below sits in plain view under an
    open floor; a deeper level needs a new view. Sim gait course 2026-10-06: every 1-high step
    re-opened the whole lava corridor (keyed to the old level) and the walk sneaked a second."""

    def verified(self, col: Column, level: int, kinds: Iterable[HazardKind], now: float, ttl: float) -> bool:
        want = tuple(kinds)
        for lv in (level, level - self.LEVEL_SLACK, level + self.LEVEL_SLACK):
            e = self.clear.get((col[0], lv, col[1]))
            if e is not None and self._fresh(e[0], now, ttl) and all(k in e[1] for k in want):
                return True
        return False

    def floor_ok(self, col: Column, level: int, limit: int, now: float, ttl: float, *, step_up: bool = False) -> bool:
        """F3-confirmed walking ground for feet ``level``, from ``limit`` blocks down (``step_up``:
        also a 1-high step, which the walk climbs with a jump)."""
        e = self.floor.get(col)
        return e is not None and self._fresh(e[1], now, ttl) and level - 1 - limit <= e[0] <= (level if step_up else level - 1)

    def deep_floor_ok(self, col: Column, level: int, limit: int, now: float, ttl: float) -> bool:
        """A floor deeper than the voluntary-drop limit but at most ``limit`` blocks below the feet
        level's floor, F3-confirmed with nothing fluid on it (a landing for a deliberate drop)."""
        e = self.deep_clear.get(col)
        d = self.drops.get(col)
        return e is not None and d is not None and e[0] == d[0] and self._fresh(e[1], now, ttl) and level - 1 - limit <= e[0] and not self.water_at(col, now, ttl)

    def drop_near(self, pos: Vec3, radius: float, now: float, ttl: float) -> list[Column]:
        """Confirmed-drop columns whose gap to ``pos`` is within ``radius`` (fresh entries only)."""
        return [c for c, (_, t) in self.drops.items() if self._fresh(t, now, ttl) and _gap(c, pos) <= radius]

    def water_at(self, col: Column, now: float, ttl: float) -> bool:
        e = self.water.get(col)
        return e is not None and self._fresh(e[1], now, ttl)

    def lava_points(self, now: float, ttl: float) -> list[Vec3]:
        return [p for p, t in self.lava.values() if self._fresh(t, now, ttl)]


def memory(mc: "MotorContext") -> HazardMemory:
    m = getattr(mc, "hazard_memory", None)
    if not isinstance(m, HazardMemory):
        m = HazardMemory()
        mc.hazard_memory = m
    return m


def lava_evidence(mc: "MotorContext", snap: Snapshot) -> tuple[list[Vec3], bool]:
    """(located lava points, any unlocated lava) from this snapshot plus recent memory."""
    mem = memory(mc)
    mem.observe(mc, snap)
    v = hazard_view(mc, snap)
    pts = list(v.lava)
    if not v.complete:
        pts += mem.lava_points(_now(snap), mc.config.hazard_memory_ticks)
    return pts, v.lava_unlocated


@dataclass
class AreaCheck:
    """Verdict on the lava columns within a radius of the feet."""

    complete: bool  # the reading vouches for everything (state / sim bodies)
    readable: bool  # complete, or a coverage at the confidence floor exists
    lava: list[Vec3]
    lava_unlocated: bool
    unverified: list[Column]

    @property
    def clear(self) -> bool:
        return self.readable and not self.lava and not self.lava_unlocated and not self.unverified

    def describe(self) -> str:
        if not self.readable:
            return "hazard channel unknown"
        if self.lava:
            return f"lava at {', '.join(f'{p.x:.1f},{p.y:.1f},{p.z:.1f}' for p in self.lava[:3])}"
        if self.lava_unlocated:
            return "lava seen at an unknown distance"
        if self.unverified:
            return f"{len(self.unverified)} columns not verified (e.g. {self.unverified[:4]})"
        return "verified clear"


def lava_check(
    mc: "MotorContext",
    snap: Snapshot,
    feet: Vec3,
    radius: float,
    *,
    sector: tuple[float, float] | None = None,
    columns: list[Column] | None = None,
) -> AreaCheck:
    """Lava within ``radius`` (horizontal gap) of ``feet``: evidence, and the columns not verified.

    Lava EVIDENCE counts anywhere within ``radius``; the verification covers the columns within
    ``radius`` (``sector``: only those within a bearing range), or exactly ``columns`` when given.
    """
    from .primitives.blocks import lava_near

    v = hazard_view(mc, snap)
    lava = lava_near(mc, snap, feet, margin=radius)
    _, unlocated = lava_evidence(mc, snap)
    if v.complete:
        return AreaCheck(True, True, lava, False, [])
    cols = list(columns) if columns is not None else columns_within(feet, radius, sector=sector)
    cov = v.coverage
    if cov is None or not cov.checks(*LAVA_KINDS):
        return AreaCheck(False, False, lava, unlocated, cols)
    mem = memory(mc)
    now, ttl, level = _now(snap), mc.config.hazard_memory_ticks, _feet_y(feet)
    seen_now = np.zeros(len(cols), bool)
    if cols and v.eye is not None and v.facing is not None:
        seen_now = columns_seen(cov, v.eye, v.facing, cols, level)
    lava_cols = {(math.floor(p.x), math.floor(p.z)) for p in lava}
    unverified = [c for c, ok in zip(cols, seen_now) if c in lava_cols or not (ok or mem.verified(c, level, LAVA_KINDS, now, ttl))]
    return AreaCheck(False, True, lava, unlocated, unverified)


def path_supported(mc: "MotorContext", snap: Snapshot, pos: Vec3, heading_yaw: float, distance: float) -> bool:
    """Every point of a straight move of ``distance`` along ``heading_yaw`` keeps the hitbox over
    at least one floor column the F3 probe confirmed (no deeper than the voluntary-drop limit)."""
    mem = memory(mc)
    mem.observe(mc, snap)
    now, ttl, level = _now(snap), mc.config.hazard_memory_ticks, _feet_y(pos)
    limit = mc.risk.max_voluntary_drop_blocks
    half = mc.facts.player_width / 2.0 - 0.01
    y = math.radians(heading_yaw)
    fx, fz = -math.sin(y), math.cos(y)
    steps = max(1, int(math.ceil((distance + half) / 0.25)))
    for i in range(1, steps + 1):
        d = min(distance + half, i * 0.25)
        cx, cz = pos.x + fx * d, pos.z + fz * d
        under = {(math.floor(cx + sx), math.floor(cz + sz)) for sx in (-half, half) for sz in (-half, half)}
        if not any(mem.floor_ok(c, level, limit, now, ttl) for c in under):
            return False
    return True


@dataclass
class PathSupport:
    """How far a straight move along a heading stays over confirmed floor (:func:`supported_distance`)."""

    distance: float  # supported up to here (``max_distance`` when all of it is)
    blocker: str | None = None  # "water" | "drop" | "unverified" at ``distance``; None when fully supported
    column: Column | None = None
    drop: int = 0  # past a deep step down's edge: how far below the feet level's floor the landing was confirmed (the probe aims that deep)


FALL_CARRY_MIN_DEPTH = 3
"""A step down at least this deep (the drops the walk takes since 2026-10-07: 3 blocks always, 4-5 when
healthy) is checked to where the player lands, not only to the edge (:func:`fall_carry_blocks`)."""
FALL_CARRY_MAX_BLOCKS = 3.0
AIR_SPEED_BPT = 0.22
"""Horizontal speed of a walk off an edge with the forward key held: the ground walking speed
(0.216 b/t) is kept in the air (air control 0.02 x 0.98 per tick against the 0.91 drag)."""


def fall_carry_blocks(depth: float) -> float:
    """How far a walk carries the player horizontally while it falls ``depth`` blocks (vanilla 1.16:
    vertical speed ``(v - 0.08) * 0.98`` per tick from rest, horizontal ~0.22 b/t). A 3-block drop
    lands ~2 blocks past the edge, a 5-block one ~2.6: the landing is NOT the column under the edge.
    Adversarial review 2026-10-07: a pit two blocks past a 5-block ledge (both F3-confirmed only at
    the edge column) took the sim player 11 blocks down (8 HP)."""
    v = d = 0.0
    ticks = 0
    while d < depth and ticks < 200:
        d += v
        v = min((v + 0.08) * 0.98, 3.92)
        ticks += 1
    return min(FALL_CARRY_MAX_BLOCKS, ticks * AIR_SPEED_BPT)


def supported_distance(mc: "MotorContext", snap: Snapshot, pos: Vec3, heading_yaw: float, max_distance: float, *, drop_limit: int | None = None, deep_limit: int | None = None) -> PathSupport:
    """Walk the move in 0.25-block steps: every step keeps the hitbox over at least one floor column
    the F3 probe confirmed (no deeper than ``drop_limit``, default the voluntary-drop limit) and over
    no column the probe found to be water. ``deep_limit``: a deeper landing, down to this many
    blocks, also supports the move when the probe reached it with nothing fluid on it
    (:meth:`HazardMemory.deep_floor_ok`: a deliberate drop of a healthy player). Returns where the
    first step fails and why."""
    mem = memory(mc)
    mem.observe(mc, snap)
    return path_support(mc, pos, heading_yaw, max_distance, _now(snap), drop_limit=drop_limit, deep_limit=deep_limit)


def path_support(mc: "MotorContext", pos: Vec3, heading_yaw: float, max_distance: float, now: float, *, drop_limit: int | None = None, deep_limit: int | None = None) -> PathSupport:
    """:func:`supported_distance` on the hazard memory as it is (no new snapshot folded in).

    Where the hitbox leaves the feet level's floor for a step down of at least
    ``FALL_CARRY_MIN_DEPTH`` blocks, the move is checked on to where the fall lands
    (:func:`fall_carry_blocks` past that point): every column the player can come down on must be
    confirmed floor within the limits from the starting level, or the step down is "unverified"
    there (the walk aims its F3 probe at it) or a "drop" (refused)."""
    mem = memory(mc)
    ttl, level = mc.config.hazard_memory_ticks, _feet_y(pos)
    limit = mc.risk.max_voluntary_drop_blocks if drop_limit is None else drop_limit
    half = mc.facts.player_width / 2.0 - 0.01
    y = math.radians(heading_yaw)
    fx, fz = -math.sin(y), math.cos(y)
    end = max_distance + half
    cap = end + FALL_CARRY_MAX_BLOCKS
    commit: float | None = None  # where the hitbox leaves the feet level's floor for a deep step down
    drop = 0

    def ok(c: Column) -> bool:
        return mem.floor_ok(c, level, limit, now, ttl, step_up=True) or (deep_limit is not None and deep_limit > limit and mem.deep_floor_ok(c, level, deep_limit, now, ttl))

    def floor_y(c: Column) -> int | None:
        e = mem.floor.get(c)
        if e is not None and mem._fresh(e[1], now, ttl):
            return e[0]
        e = mem.deep_clear.get(c)
        return e[0] if e is not None and mem._fresh(e[1], now, ttl) else None

    # water columns the hitbox already overlaps (a shore step) are no reason to refuse every move:
    # live T1 2026-10-06 trial 08, every walk in every direction failed motor.water_ahead for the
    # column the player stood beside, for 60 s. A move is refused only where the hitbox would
    # leave the dry floor for water (no confirmed dry floor column left under it).
    start_under = {(math.floor(pos.x + sx), math.floor(pos.z + sz)) for sx in (-half, half) for sz in (-half, half)}
    i = 0
    while True:
        i += 1
        d = min(end, i * 0.25)
        cx, cz = pos.x + fx * d, pos.z + fz * d
        under = {(math.floor(cx + sx), math.floor(cz + sz)) for sx in (-half, half) for sz in (-half, half)}
        here = max(0.0, d - half) if commit is None else commit  # past the edge the walk is committed at the edge
        dry = {c for c in under if not mem.water_at(c, now, ttl)}
        wet = [c for c in under if c not in dry and c not in start_under]
        if wet and not dry:
            return PathSupport(here, "water", wet[0], drop)
        under = dry or under  # the floor below must be confirmed on the dry columns
        supports = [c for c in under if ok(c)]
        if not supports:
            deep = [
                c for c in under
                if ((e := mem.drops.get(c)) is not None and mem._fresh(e[1], now, ttl))
                or ((g := mem.floor.get(c)) is not None and mem._fresh(g[1], now, ttl) and g[0] < level - 1 - limit)
            ]
            if deep:
                return PathSupport(here, "drop", deep[0], drop)
            return PathSupport(here, "unverified", next(iter(under)), drop)
        if commit is None:
            ys = [fy for c in supports if (fy := floor_y(c)) is not None]
            if ys and max(ys) <= level - 1 - FALL_CARRY_MIN_DEPTH:
                # the hitbox leaves the feet level's floor here: the fall lands further on, and a
                # blocker there is reported at this point (past it nothing can stop the fall)
                commit, drop = here, level - 1 - max(ys)
                end = min(cap, max(end, d + fall_carry_blocks(drop)))
        if d >= end - 1e-9:
            return PathSupport(max_distance)


async def survey_lava(
    mc: "MotorContext",
    snap: Snapshot,
    feet: Vec3,
    radius: float,
    *,
    sector: tuple[float, float] | None = None,
    columns: list[Column] | None = None,
    stepping: bool | None = None,
    max_looks: int | None = None,
) -> Snapshot:
    """Look around (never move) until the lava columns of :func:`lava_check` (same ``radius``,
    ``sector``, ``columns``) are verified, lava is seen, or no candidate look would verify more.
    Candidates: eight yaws 45 degrees apart from the current one, at each of
    ``config.hazard_survey_pitches``; the one verifying the most unverified columns (predicted
    with this view's overlay mask) goes first. Returns the latest snapshot."""
    from .context import F3, MotorAbort
    from .primitives.aim import look_to

    cfg = mc.config
    if not cfg.hazard_survey:
        return snap
    looks = cfg.hazard_survey_max_looks if max_looks is None else max_looks
    tried: set[tuple[float, float]] = set()
    for _ in range(max(0, looks)):
        chk = lava_check(mc, snap, feet, radius, sector=sector, columns=columns)
        if chk.complete or not chk.readable or chk.lava or chk.lava_unlocated or not chk.unverified:
            return snap
        v = hazard_view(mc, snap)
        if v.eye is None or v.facing is None or v.coverage is None:
            return snap
        level = _feet_y(feet)
        best: tuple[int, Facing] | None = None
        base = v.facing.yaw
        for k in range(8):
            for pitch in cfg.hazard_survey_pitches:
                cand = Facing(wrap_degrees(base + 45.0 * k), float(pitch))
                key = (round(cand.yaw, 1), round(cand.pitch, 1))
                if key in tried:
                    continue
                gain = int(columns_seen(v.coverage, v.eye, cand, chk.unverified, level).sum())
                if best is None or gain > best[0]:
                    best = (gain, cand)
        if best is None or best[0] == 0:
            return snap
        tried.add((round(best[1].yaw, 1), round(best[1].pitch, 1)))
        try:
            # a coarse look is enough: the coverage is evaluated at the facing F3 actually reports
            await look_to(mc, best[1], tol_deg=cfg.hazard_survey_tol_deg, stepping=stepping, max_steps=cfg.hazard_survey_look_steps)
        except MotorAbort as abort:
            if abort.result.reason != "motor.aim_not_converged":
                raise  # an enderman under the crosshair, F3 lost: the caller's primitive stops
        snap = await mc.snap(F3, ObsChannel.HAZARDS)
    return snap


def cell_in_view(mc: "MotorContext", snap: Snapshot, cell: Any, *, inset: float = 0.1) -> bool:
    """The interior of ``cell`` (its centre and the centres of its six faces, ``inset`` inside)
    lies in the verified part of this snapshot's view: lava filling it or behind any of its
    faces would have been seen."""
    v = hazard_view(mc, snap)
    if v.complete:
        return True
    cov = v.coverage
    if cov is None or v.eye is None or v.facing is None or not cov.checks(*LAVA_KINDS):
        return False
    cx, cy, cz = cell.x + 0.5, cell.y + 0.5, cell.z + 0.5
    a = 0.5 - inset
    pts = np.array(
        [(cx, cy, cz), (cx + a, cy, cz), (cx - a, cy, cz), (cx, cy + a, cz), (cx, cy - a, cz), (cx, cy, cz + a), (cx, cy, cz - a)],
        dtype=np.float64,
    )
    return bool(cov.sees_many(v.eye, v.facing, pts).all())


__all__ = [
    "AreaCheck",
    "HazardMemory",
    "HazardView",
    "cell_in_view",
    "columns_seen",
    "columns_within",
    "corridor_columns",
    "hazard_view",
    "lava_check",
    "lava_evidence",
    "memory",
    "PathSupport",
    "path_supported",
    "supported_distance",
    "path_support",
    "fall_carry_blocks",
    "supported_floor_y",
    "survey_lava",
]
