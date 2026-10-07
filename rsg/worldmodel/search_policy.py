"""The coded long-horizon search policy: where to look next for a biome, structure or resource.

The LLM chooses WHAT to look for and WHEN to change strategy (``use_skill skill=search.target
target=warped_forest``); this module chooses WHERE, leg by leg, from the perception-only spatial
memory (:mod:`rsg.worldmodel.spatial`). It is pure (no body, no I/O): :func:`decide` reads the
memory and a :class:`SearchState` and returns one :class:`Decision` - ``found`` / ``go`` (a
waypoint, and whether to probe there) / ``give_up`` (a reason and a switch hint). The skill that
walks and probes is :mod:`rsg.commander.search_skill`; the offline benchmark on simulated worlds is
:mod:`rsg.commander.search_bench`.

How a waypoint is chosen
------------------------
* **Slots.** The search area is tiled into square slots ``slot_factor`` (1.6 for Nether structures, 2.0 otherwise; tuned on
  :mod:`rsg.commander.search_bench` seeds 1-40) x reach wide (reach = the probe's
  sight + the target's own smallest radius; a probe at a slot's centre sees nearly all of it). A slot
  is *covered* (never searched again) when >= 2/3 of its 3x3 sample points are either in cells the
  memory has seen (``SpatialMemory.seen_cells``: the walked path and ``seen_radius_cells`` around it)
  or within ``reach`` of a recorded probe of the kind that can see the target
  (``SpatialMemory.record_probe``).
* **Region-aware targets** (bastion / fortress / any Nether structure; villages). The 1.16.1
  structure grid puts at most one structure in each region, and its start chunk lies in the
  region's start box (Nether: 432-block regions, start box 368 = 23 chunks, P(fortress) 0.4,
  P(generated bastion) 0.6 x (1 - 0.16 basalt failures); village: spacing 32 / separation 8
  chunks = 512-block cells, start box 384, P(village) an assumption). Slots tile only the start
  boxes. A region whose start box already holds a found structure of the same family is
  *resolved*: searching it for the other type is pointless (a bastion there means no fortress).
  Each open slot's value is the posterior probability that the region's target starts in that
  slot given the covered part was empty: ``p / (n * (1 - p * (1 - u)))`` (``n`` slots, ``u`` the
  open fraction).
* **Biomes / resources** (warped forest, lava, surface iron): slots tile the disc of
  ``max_radius`` around the search origin with a uniform value (x3 inside a bearing hint's wedge).
* **Choice.** The open slot with the highest ``value / (d_here + w_origin * d_origin + penalties
  + leg / 2)``: expected finds per block walked, with an expanding-sweep pull toward the origin
  (inner ground first, little back-tracking). Penalties: the slot lies along a bearing the memory
  marks unsafe (lava / drop / death / repeated blocks near here) or along a bearing whose leg
  failed from near here. Slots in dead-end cells are skipped. A slot farther than ``leg`` is
  approached in legs; a leg end is probed only when its own point is not yet covered.
* **Give-up rules** (the LLM then switches strategy): ``exhausted`` (no open slot within
  ``max_radius``, or for region targets P(target in any open region) < ``min_remaining``),
  ``budget_spent`` (legs or blocks walked over the target's limits), ``legs_failing`` (3 legs in
  a row failed), ``wrong_dimension``.

Coordinates are F3 blocks of the search dimension; yaw is F3 yaw (0 = south / +Z, 90 = west).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from .spatial import SpatialMemory, bearing, dim_key, wrap

NETHER = "the_nether"
OVERWORLD = "overworld"

NETHER_PROBE = "nether_probe"  # nether.structure_search's turn-round + entity counter (+ pie chart)
SURVEY = "survey"  # an 8-view look round (commander.survey)


@dataclass(frozen=True)
class RegionGrid:
    """A structure placement grid: one structure (of ``family``) per ``size`` region, start chunk in
    the first ``span`` blocks of the region on each axis, the target with probability ``p_target``."""

    size: float
    span: float
    p_target: float
    family: tuple[str, ...]  # found kinds that resolve a region (any of them inside its start box)
    source: str = ""

    def region_of(self, x: float, z: float) -> tuple[int, int]:
        return math.floor(x / self.size), math.floor(z / self.size)

    def start_box(self, r: tuple[int, int]) -> tuple[float, float, float, float]:
        x0, z0 = r[0] * self.size, r[1] * self.size
        return x0, z0, x0 + self.span, z0 + self.span


# Nether placement (facts nether.region_size 432, nether.structure_placement_range_chunks 23,
# nether.fortress_probability 0.4, nether.bastion_basalt_fail_fraction 0.16 an ASSUMPTION; see
# rsg/calculators/structures.py). The skill rebuilds these from the run's fact base when it can.
NETHER_FAMILY = ("structure:bastion", "bastion", "structure:fortress", "fortress")
P_FORTRESS = 0.4
P_BASTION = 0.6 * (1.0 - 0.16)
# Overworld villages, 1.16.1 (StructureFeature village spacing 32 / separation 8 chunks): one start per
# 512-block cell inside its first 384 blocks. Whether the cell's biome allows a village is unknown to the
# agent, so P(village in a cell) is an ASSUMPTION (0.35), not a fact.
VILLAGE_FAMILY = ("structure:village", "village")
P_VILLAGE = 0.35


def nether_grid(want: str, *, size: float = 432.0, span: float = 368.0, p_fortress: float = P_FORTRESS, p_bastion: float = P_BASTION, source: str = "defaults") -> RegionGrid:
    p = {"fortress": p_fortress, "bastion": p_bastion}.get(want, p_fortress + p_bastion)
    return RegionGrid(size, span, min(1.0, p), NETHER_FAMILY, source)


@dataclass(frozen=True)
class TargetSpec:
    name: str
    dim: str
    kinds: tuple[str, ...]  # memory resource kinds / landmark kinds that count as found
    probe: str  # NETHER_PROBE | SURVEY: the probe that can see this target
    sight: float  # blocks a probe of that kind covers for this target (an assumption until calibrated live)
    leg: float  # longest leg between decisions
    max_radius: float  # from the search origin
    max_legs: int  # over all calls of one search
    max_travel: float  # blocks walked over all calls of one search
    grid: RegionGrid | None = None
    w_origin: float = 0.25  # expanding-sweep pull toward the origin (0.25 best or tied on the bench for every target)
    min_remaining: float = 0.05  # region targets: give up below this P(target in an open region)
    switch: str = ""  # what to consider instead (information for the LLM, never acted on here)
    extent: float = 0.0  # smallest radius of the target itself (a biome patch, a village): seen from sight + extent
    slot_factor: float = 2.0  # slot side / reach (<= 2.12 so a probe at the centre still covers 2/3 of its samples)

    @property
    def reach(self) -> float:
        """How far from a probe a target's reference point can lie and still be seen."""
        return self.sight + self.extent


TARGETS: dict[str, TargetSpec] = {
    "bastion": TargetSpec("bastion", NETHER, ("structure:bastion", "bastion"), NETHER_PROBE, 64.0, 128.0, 900.0, 60, 3000.0, nether_grid("bastion"), 0.25, slot_factor=1.6,
                          switch="no bastion: pearls from warped-forest endermen (target=warped_forest), or a fortress-first route"),
    "fortress": TargetSpec("fortress", NETHER, ("structure:fortress", "fortress"), NETHER_PROBE, 64.0, 128.0, 900.0, 60, 3000.0, nether_grid("fortress"), 0.25, slot_factor=1.6,
                           switch="no fortress: nether.search_step_out one region further, or exit and enter from a new portal"),
    "nether_structure": TargetSpec("nether_structure", NETHER, NETHER_FAMILY, NETHER_PROBE, 64.0, 128.0, 900.0, 60, 3000.0, nether_grid("any"), 0.25, slot_factor=1.6,
                                   switch="no structure: nether.search_step_out, or a new portal"),
    "warped_forest": TargetSpec("warped_forest", NETHER, ("warped_forest",), NETHER_PROBE, 48.0, 96.0, 640.0, 40, 2000.0, None, 0.25,
                                switch="no warped forest: pearls by bastion barter, or overworld endermen at night", extent=30.0),
    "village": TargetSpec("village", OVERWORLD, VILLAGE_FAMILY, SURVEY, 80.0, 160.0, 800.0, 40, 2000.0, RegionGrid(512.0, 384.0, P_VILLAGE, VILLAGE_FAMILY, "assumption"), 0.25,
                          switch="no village: the structureless route (craft_kit gather=true, iron from caves / golem-free)", extent=32.0),
    "lava": TargetSpec("lava", OVERWORLD, ("lava", "lava_pool", "cave_lava"), SURVEY, 40.0, 64.0, 320.0, 40, 1200.0, None, 0.25,
                       switch="no surface lava: find_lava cave=true, or a ruined portal"),
    "surface_iron": TargetSpec("surface_iron", OVERWORLD, ("ore:iron",), SURVEY, 16.0, 48.0, 200.0, 40, 800.0, None, 0.25,
                               switch="no exposed iron: mine_down to the iron band (y 16-55) instead"),
}
TARGET_NAMES: tuple[str, ...] = tuple(TARGETS)


def target_spec(name: str, *, grid: RegionGrid | None = None, max_radius: float | None = None) -> TargetSpec:
    """The spec of ``name`` (KeyError when unknown), optionally with a grid from facts or a radius override."""
    t = TARGETS[name]
    upd: dict[str, Any] = {}
    if grid is not None and t.grid is not None:
        upd["grid"] = grid
    if max_radius is not None:
        upd["max_radius"] = float(max_radius)
    if not upd:
        return t
    return TargetSpec(**{**{f: getattr(t, f) for f in t.__dataclass_fields__}, **upd})


# -- state -----------------------------------------------------------------------------------------------------------
@dataclass
class SearchState:
    """One search (target x dimension) across calls; kept in ``SpatialMemory.searches``."""

    target: str
    dim: str
    origin: tuple[float, float]
    started_t: float = 0.0
    calls: int = 0
    legs: int = 0
    legs_failed: int = 0
    consecutive_failures: int = 0
    probes: int = 0
    travelled: float = 0.0
    failures: list[tuple[float, float, float, float]] = field(default_factory=list)  # (x, z, yaw, t) of failed legs
    hints: list[tuple[float, float, float]] = field(default_factory=list)  # (x, z, yaw): favour this bearing from there
    known_at_start: list[tuple[str, float, float]] = field(default_factory=list)  # ignored when new_only
    new_only: bool = False
    last: str = ""
    done: str | None = None  # "found" or a give-up reason (a new call re-opens it)

    @property
    def key(self) -> str:
        return state_key(self.target, self.dim)

    def leg_done(self, frm: tuple[float, float], to: tuple[float, float]) -> None:
        self.legs += 1
        self.travelled += math.hypot(to[0] - frm[0], to[1] - frm[1])
        self.consecutive_failures = 0

    def leg_failed(self, frm: tuple[float, float], aim: tuple[float, float], reached: tuple[float, float], *, t: float = 0.0) -> None:
        self.legs += 1
        self.legs_failed += 1
        self.consecutive_failures += 1
        self.travelled += math.hypot(reached[0] - frm[0], reached[1] - frm[1])
        self.failures.append((frm[0], frm[1], bearing(frm[0], frm[1], aim[0], aim[1]), t))
        del self.failures[:-24]

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["origin"] = [round(self.origin[0], 1), round(self.origin[1], 1)]
        d["travelled"] = round(self.travelled, 1)
        return d

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "SearchState":
        o = d.get("origin") or (0.0, 0.0)
        return cls(
            target=str(d["target"]),
            dim=str(d["dim"]),
            origin=(float(o[0]), float(o[1])),
            started_t=float(d.get("started_t", 0.0)),
            calls=int(d.get("calls", 0)),
            legs=int(d.get("legs", 0)),
            legs_failed=int(d.get("legs_failed", 0)),
            consecutive_failures=int(d.get("consecutive_failures", 0)),
            probes=int(d.get("probes", 0)),
            travelled=float(d.get("travelled", 0.0)),
            failures=[tuple(map(float, f)) for f in d.get("failures") or ()],  # type: ignore[misc]
            hints=[tuple(map(float, h)) for h in d.get("hints") or ()],  # type: ignore[misc]
            known_at_start=[(str(k[0]), float(k[1]), float(k[2])) for k in d.get("known_at_start") or ()],
            new_only=bool(d.get("new_only", False)),
            last=str(d.get("last", "")),
            done=d.get("done"),
        )


def state_key(target: str, dim: str) -> str:
    return f"{target}@{dim_key(dim)}"


def state_for(mem: SpatialMemory, target: str, *, dim: str | None = None, here: tuple[float, float] | None = None, new_only: bool = False, origin_radius: float = 200.0) -> SearchState:
    """The search state of ``target`` in ``dim`` (default: the memory's dimension), created on first use.

    The origin is the nearest portal landmark within ``origin_radius`` of here (the Nether portal for a
    Nether search: structures are placed relative to the region grid, and every leg starts and ends near
    the way home), else here."""
    d = dim_key(dim or TARGETS[target].dim)  # a search lives in its target's dimension
    k = state_key(target, d)
    st = mem.searches.get(k)
    if isinstance(st, Mapping):
        st = SearchState.from_json(st)
        mem.searches[k] = st
    if isinstance(st, SearchState):
        if new_only and not st.new_only:
            st.new_only = True
            st.known_at_start = _known(mem, TARGETS[target], d)
        return st
    if here is None:
        here = (mem.pos[0], mem.pos[2]) if mem.pos is not None else (0.0, 0.0)
    origin = here
    portals = [l for l in mem.landmarks_in(d) if l.kind in ("nether_portal", "ow_portal", "portal")]
    if portals:
        p = min(portals, key=lambda l: math.hypot(l.x - here[0], l.z - here[1]))
        if math.hypot(p.x - here[0], p.z - here[1]) <= origin_radius:
            origin = (p.x, p.z)
    st = SearchState(target=target, dim=d, origin=origin, started_t=mem.t, new_only=new_only)
    if new_only:
        st.known_at_start = _known(mem, TARGETS[target], d)
    mem.searches[k] = st
    return st


# -- found -----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Found:
    kind: str
    x: float
    z: float
    distance: float
    yaw: float
    source: str  # "coords" (CoordinateBook entry) | "spatial" (own record) | "sighting" (detector / spotter)
    approx: bool


def _known_items(mem: SpatialMemory, kinds: Iterable[str], dim: str) -> list[tuple[str, float, float, str, bool]]:
    ks = set(kinds)
    out: list[tuple[str, float, float, str, bool]] = []
    for l in mem.landmarks_in(dim):
        if l.kind in ks:
            out.append((l.kind, l.x, l.z, l.source, False))  # coords (CoordinateBook) or spatial (own record)
    for c in mem.grid(dim).cells.values():
        for kind, s in c.res.items():
            if kind in ks:
                out.append((kind, s.x, s.z, "sighting", s.approx))
    return out


def _known(mem: SpatialMemory, spec: TargetSpec, dim: str) -> list[tuple[str, float, float]]:
    return [(k, x, z) for k, x, z, _s, _a in _known_items(mem, spec.kinds, dim)]


def find_known(mem: SpatialMemory, spec: TargetSpec, here: tuple[float, float], *, dim: str | None = None, state: SearchState | None = None) -> Found | None:
    """The nearest known instance of the target in ``dim`` (None when there is none)."""
    d = dim_key(dim or mem.dim or spec.dim)
    old = state.known_at_start if state is not None and state.new_only else ()
    best: Found | None = None
    for kind, x, z, src, approx in _known_items(mem, spec.kinds, d):
        if any(math.hypot(x - ox, z - oz) < 16.0 for _k, ox, oz in old):
            continue
        dist = math.hypot(x - here[0], z - here[1])
        if best is None or dist < best.distance:
            best = Found(kind, x, z, dist, bearing(here[0], here[1], x, z), src, approx)
    return best


# -- coverage --------------------------------------------------------------------------------------------------------
class Coverage:
    """What counts as searched for one target: seen cells + probe discs of the target's probe kind."""

    def __init__(self, mem: SpatialMemory, spec: TargetSpec, dim: str) -> None:
        self.mem = mem
        self.cb = mem.cfg.cell_blocks
        self.seen = mem.seen_cells(dim)
        self.sight = spec.reach
        self.bucket = max(8.0, spec.reach)
        self.idx: dict[tuple[int, int], list[tuple[float, float]]] = {}
        for _t, x, z, _k in mem.probes_in(dim, (spec.probe,)):
            self.idx.setdefault((math.floor(x / self.bucket), math.floor(z / self.bucket)), []).append((x, z))

    def point(self, x: float, z: float) -> bool:
        if (math.floor(x / self.cb), math.floor(z / self.cb)) in self.seen:
            return True
        bx, bz = math.floor(x / self.bucket), math.floor(z / self.bucket)
        s2 = self.sight * self.sight
        for ax in (-1, 0, 1):
            for az in (-1, 0, 1):
                for px, pz in self.idx.get((bx + ax, bz + az), ()):
                    if (px - x) ** 2 + (pz - z) ** 2 <= s2:
                        return True
        return False

    def square(self, cx: float, cz: float, half: float) -> float:
        """Covered fraction of the square slot centred (cx, cz) (3 x 3 samples)."""
        n = 0
        for fx in (-2.0 / 3.0, 0.0, 2.0 / 3.0):
            for fz in (-2.0 / 3.0, 0.0, 2.0 / 3.0):
                n += self.point(cx + fx * half, cz + fz * half)
        return n / 9.0

    def open_centroid(self, cx: float, cz: float, half: float) -> tuple[float, float] | None:
        """Mean of the slot's uncovered sample points (None when all are covered)."""
        pts = [(cx + fx * half, cz + fz * half) for fx in (-2.0 / 3.0, 0.0, 2.0 / 3.0) for fz in (-2.0 / 3.0, 0.0, 2.0 / 3.0)]
        open_ = [p for p in pts if not self.point(*p)]
        if not open_:
            return None
        return sum(p[0] for p in open_) / len(open_), sum(p[1] for p in open_) / len(open_)


COVERED_FRAC = 2.0 / 3.0


@dataclass
class Slot:
    x: float
    z: float
    region: tuple[int, int] | None
    value: float
    covered: float


@dataclass(frozen=True)
class RegionStatus:
    region: tuple[int, int]
    slots: int
    open: int
    resolved_by: str | None  # a found kind of the family inside the start box
    posterior: float  # P(the target starts in an open slot of this region)


def _slot_side(spec: TargetSpec) -> float:
    return spec.reach * spec.slot_factor


def region_slots(spec: TargetSpec, cov: Coverage, origin: tuple[float, float], found: Sequence[tuple[str, float, float]]) -> tuple[list[Slot], list[RegionStatus]]:
    """Open slots of the region grid's start boxes within ``max_radius`` (plus a per-region report)."""
    g = spec.grid
    assert g is not None
    n1 = max(1, math.ceil(g.span / _slot_side(spec)))
    side = g.span / n1
    half = side / 2.0
    ox, oz = origin
    r = spec.max_radius
    rx0, rz0 = g.region_of(ox - r, oz - r)
    rx1, rz1 = g.region_of(ox + r, oz + r)
    slots: list[Slot] = []
    report: list[RegionStatus] = []
    margin = 24.0  # found positions are estimates (bearing + distance): a little slack round the start box
    for rx in range(rx0, rx1 + 1):
        for rz in range(rz0, rz1 + 1):
            x0, z0, x1, z1 = g.start_box((rx, rz))
            # the start box's nearest point to the origin must lie within the radius
            nx, nz = min(max(ox, x0), x1), min(max(oz, z0), z1)
            if math.hypot(nx - ox, nz - oz) > r:
                continue
            res = next((k for k, x, z in found if x0 - margin <= x <= x1 + margin and z0 - margin <= z <= z1 + margin), None)
            # the region's prior spreads over ALL its start-box slots; only those within the radius are offered
            total = n1 * n1
            open_: list[Slot] = []
            for i in range(n1):
                for j in range(n1):
                    cx, cz = x0 + (i + 0.5) * side, z0 + (j + 0.5) * side
                    f = cov.square(cx, cz, half)
                    if f < COVERED_FRAC:
                        open_.append(Slot(cx, cz, (rx, rz), 0.0, f))
            u = len(open_) / total
            if res is not None:
                report.append(RegionStatus((rx, rz), total, len(open_), res, 0.0))
                continue
            p = g.p_target
            denom = 1.0 - p * (1.0 - u)
            post = p * u / denom if denom > 0 else 0.0
            per = post / len(open_) if open_ else 0.0
            offered = [s for s in open_ if math.hypot(s.x - ox, s.z - oz) <= r + half]
            for s in offered:
                s.value = per
            slots.extend(offered)
            # the remaining-probability give-up rule counts only the reachable part of the region
            report.append(RegionStatus((rx, rz), total, len(offered), None, per * len(offered)))
    return slots, report


def disc_slots(spec: TargetSpec, cov: Coverage, origin: tuple[float, float], hints: Sequence[tuple[float, float, float]] = ()) -> list[Slot]:
    """Open slots of the disc of ``max_radius`` around the origin (lattice anchored at the origin)."""
    side = _slot_side(spec)
    half = side / 2.0
    ox, oz = origin
    n = int(math.ceil(spec.max_radius / side))
    out: list[Slot] = []
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            cx, cz = ox + i * side, oz + j * side
            if math.hypot(cx - ox, cz - oz) > spec.max_radius:
                continue
            f = cov.square(cx, cz, half)
            if f >= COVERED_FRAC:
                continue
            v = 1.0
            for hx, hz, hy in hints:
                d = math.hypot(cx - hx, cz - hz)
                if d <= 400.0 and (d < side or abs(wrap(bearing(hx, hz, cx, cz) - hy)) <= 25.0):
                    v = 3.0
            out.append(Slot(cx, cz, None, v, f))
    return out


# -- the decision ----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Decision:
    kind: str  # found | go | give_up
    reason: str = ""  # give_up: exhausted | budget_spent | legs_failing | wrong_dimension
    detail: str = ""
    waypoint: tuple[float, float] | None = None  # go: where to walk next (one leg)
    probe: bool = False  # go: probe at the waypoint
    slot: tuple[float, float] | None = None  # go: the slot the leg heads for
    region: tuple[int, int] | None = None
    value: float = 0.0
    found: Found | None = None
    open_slots: int = 0
    regions: tuple[RegionStatus, ...] = ()


def _penalty(here: tuple[float, float], slot: tuple[float, float], unsafe: Sequence[float], failures: Sequence[tuple[float, float, float, float]], leg: float) -> float:
    if math.hypot(slot[0] - here[0], slot[1] - here[1]) < 4.0:
        return 0.0
    b = bearing(here[0], here[1], slot[0], slot[1])
    pen = 0.0
    for y in unsafe:
        if abs(wrap(b - y)) <= 15.0:
            pen += 2.0 * leg
    for fx, fz, fy, _t in failures:
        if math.hypot(fx - here[0], fz - here[1]) <= 48.0 and abs(wrap(b - fy)) <= 30.0:
            pen += 2.0 * leg
    return pen


def decide(mem: SpatialMemory, state: SearchState, spec: TargetSpec | None = None, *, here: tuple[float, float] | None = None) -> Decision:
    """The next step of the search (see the module docstring)."""
    spec = spec or TARGETS[state.target]
    if here is None:
        if mem.pos is None:
            return Decision("give_up", "no_position", "no F3 position in the spatial memory yet")
        here = (mem.pos[0], mem.pos[2])
    cur = dim_key(mem.dim or state.dim)
    if cur != state.dim or spec.dim != state.dim:
        return Decision("give_up", "wrong_dimension", f"{spec.name} is searched in {spec.dim}; now in {cur}")
    f = find_known(mem, spec, here, dim=state.dim, state=state)
    if f is not None:
        return Decision("found", "found", f"{f.kind} at ({f.x:.0f},{f.z:.0f}){'~' if f.approx else ''} {f.distance:.0f}b yaw {f.yaw:.0f} ({f.source})", found=f)
    if state.consecutive_failures >= 3:
        return Decision("give_up", "legs_failing", f"{state.consecutive_failures} legs in a row failed; {spec.switch}")
    if state.legs >= spec.max_legs or state.travelled >= spec.max_travel:
        return Decision("give_up", "budget_spent", f"{state.legs} legs, {state.travelled:.0f} blocks walked (limits {spec.max_legs} / {spec.max_travel:.0f}); {spec.switch}")
    cov = Coverage(mem, spec, state.dim)
    regions: list[RegionStatus] = []
    if spec.grid is not None:
        fam = [(k, x, z) for k, x, z, _s, _a in _known_items(mem, spec.grid.family, state.dim)]
        slots, regions = region_slots(spec, cov, state.origin, fam)
        p_none = 1.0
        for rs in regions:
            p_none *= 1.0 - rs.posterior
        if slots and 1.0 - p_none < spec.min_remaining:
            return Decision("give_up", "exhausted", f"P({spec.name} in an open region within {spec.max_radius:.0f}) = {1.0 - p_none:.2f}; {spec.switch}", regions=tuple(regions))
    else:
        slots = disc_slots(spec, cov, state.origin, state.hints)
    slots = [s for s in slots if mem.is_dead_end(s.x, s.z, state.dim) is None]
    if not slots:
        return Decision("give_up", "exhausted", f"every slot within {spec.max_radius:.0f} of ({state.origin[0]:.0f},{state.origin[1]:.0f}) searched; {spec.switch}", regions=tuple(regions))
    unsafe = [fr.yaw for fr in mem.frontier(here[0], here[1], state.dim) if fr.blocked is not None]
    ox, oz = state.origin
    best: tuple[float, Slot] | None = None
    for s in slots:
        dh = math.hypot(s.x - here[0], s.z - here[1])
        do = math.hypot(s.x - ox, s.z - oz)
        cost = dh + spec.w_origin * do + _penalty(here, (s.x, s.z), unsafe, state.failures, spec.leg) + spec.leg / 2.0
        score = s.value / cost
        if best is None or score > best[0] + 1e-12:
            best = (score, s)
    assert best is not None
    s = best[1]
    aim = (s.x, s.z)
    if cov.point(s.x, s.z):
        # the slot's centre is already seen (a probe on the way stood near it): aim at its unseen part instead
        aim = cov.open_centroid(s.x, s.z, _slot_side(spec) / 2.0) or aim
    dh = math.hypot(aim[0] - here[0], aim[1] - here[1])
    if dh <= spec.leg:
        wp, probe = aim, True
    else:
        k = spec.leg / dh
        wp = (here[0] + (aim[0] - here[0]) * k, here[1] + (aim[1] - here[1]) * k)
        probe = not cov.point(wp[0], wp[1])
    why = f"slot ({s.x:.0f},{s.z:.0f}) {'region ' + str(s.region) + ' ' if s.region else ''}value {s.value:.3f}, {dh:.0f}b away, {len(slots)} open"
    return Decision("go", "", why, waypoint=wp, probe=probe, slot=(s.x, s.z), region=s.region, value=s.value, open_slots=len(slots), regions=tuple(regions))


# -- reporting -------------------------------------------------------------------------------------------------------
def summary_line(state: SearchState, decision: Decision | None = None) -> str:
    """One line for the MAP block / logs."""
    bits = [f"search {state.target}: {state.legs} legs {state.travelled:.0f}b, {state.probes} probes"]
    if state.legs_failed:
        bits.append(f"{state.legs_failed} legs failed")
    if decision is not None and decision.regions:
        res = sum(1 for r in decision.regions if r.resolved_by)
        bits.append(f"regions {len(decision.regions)} ({res} resolved)")
    if decision is not None and decision.open_slots:
        bits.append(f"{decision.open_slots} open slots")
    if state.done:
        bits.append(f"[{state.done}]")
    elif state.last:
        bits.append(state.last[:60])
    return ", ".join(bits)


def summary_lines(mem: SpatialMemory, *, dim: str | None = None, max_n: int = 2) -> list[str]:
    d = dim_key(dim or mem.dim or OVERWORLD)
    out = []
    for k, st in list(mem.searches.items()):
        if isinstance(st, Mapping):
            try:
                st = SearchState.from_json(st)
            except Exception:  # noqa: BLE001
                continue
        if isinstance(st, SearchState) and st.dim == d:
            out.append(summary_line(st))
    return out[-max_n:]


__all__ = [
    "COVERED_FRAC",
    "Coverage",
    "Decision",
    "Found",
    "NETHER",
    "NETHER_PROBE",
    "OVERWORLD",
    "RegionGrid",
    "RegionStatus",
    "SURVEY",
    "SearchState",
    "Slot",
    "TARGETS",
    "TARGET_NAMES",
    "TargetSpec",
    "decide",
    "disc_slots",
    "find_known",
    "nether_grid",
    "region_slots",
    "state_for",
    "state_key",
    "summary_line",
    "summary_lines",
    "target_spec",
]
