"""``nether.structure_search`` and ``nether.search_step_out``: finding a bastion or a fortress.

A probe at one point (:func:`probe`) reads, in this order:

1. the detector while turning round (structure detections give a bearing and a distance; a
   teal forest seen on the way is recorded too);
2. the F3 entity counter ``b - (M + C)`` (median of a few reads) against the calibrated
   threshold (fact ``bastion.entity_counter_threshold``, V09; the band below it down to
   ``counter_partial_floor`` is "partial or false, re-test after moving"); when a bastion is
   loaded, a yaw sweep at the alignment FOV (30) takes the peak of ``E: a`` as its bearing;
3. the Shift+F3 pie chart, descended tick > level > entities > blockEntities, for a
   ``mob_spawner`` entry, then the pie-ray: render distance down ``pie_drop_chunks`` (F3+Shift+F),
   read; up ``pie_raise_chunks`` (F3+F), chunk borders on (F3+G), and one step across the chunk
   border in each cardinal direction (then the diagonals) until the entry comes back: that
   direction is the spawner bearing; the render distance and the borders are restored. It only
   breaks ties (V10; a treasure bastion's magma-cube spawner is a known false positive): a
   spawner bearing is recorded as a signal, never as a fortress position. A body without the
   chords skips the step it cannot do (noted);
4. the F3 biome line (a warped forest underfoot is recorded with the exact position; one seen
   with a distance estimate is proposed at that point, one seen without a distance is published
   as a bearing only, never as a made-up position).

Bearings become CoordinateBook proposals (BASTION / FORTRESS with ``bearing_yaw``, ``method``
and a low confidence for counter-only bearings: a bearing is not a position) and
``nether.structure_signal`` events. The search walks the probe points of the inner quadrants in
the calculator's order (``nether_quadrant_search_order``: the ++ quadrant first at the origin)
and publishes ``nether.search_progress`` (the supervisor's ``inner_quadrants_exhausted``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from rsg.calculators.structures import nether_quadrant_search_order
from rsg.motor.fov import client_profile
from rsg.core.evidence import EvidenceKind
from rsg.core.input_policy import PIE_DIGITS, Chord
from rsg.core.ledger import CoordKind
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3
from rsg.motor.geometry import Heading
from rsg.motor.primitives.aim import entities_rendered
from rsg.skills.survival.base import SkillFailure

from .base import DETECTIONS, F3, IN_NETHER, NetherRun, NetherSkill, make_spec
from .events import SearchProgress, StructureSignal
from .geometry import bearing_point, probe_points, quadrants_from_calc, step_out_target
from .reading import BIOME_WARPED, STRUCTURE_BASTION, STRUCTURE_FORTRESS, WARPED_BIOME_ID, CounterClass, classify_counter, counter_signal, pie_child_index, pie_spawner_share
from .travel import travel

NAME_SEARCH = "nether.structure_search"
NAME_STEP_OUT = "nether.search_step_out"


@dataclass
class ProbeResult:
    """What one probe point showed (every field observed or computed from observations)."""

    position: tuple[float, float, float]
    counter: float | None = None
    counter_class: CounterClass = CounterClass.UNKNOWN
    bastion_yaw: float | None = None
    bastion_distance: float | None = None
    fortress_yaw: float | None = None
    fortress_distance: float | None = None
    spawner_share: float | None = None
    spawner_yaw: float | None = None
    warped_forest: tuple[float, float, float] | None = None
    warped_forest_yaw: float | None = None
    found: list[str] = field(default_factory=list)


async def _turn_round(run: NetherRun, res: ProbeResult, here: Vec3) -> None:
    """Look round in 45-degree steps collecting structure and warped-forest detections."""
    s, _ = await run.position()
    base = s.facing.yaw if s.facing is not None else 0.0
    best: dict[str, tuple[float, float | None, float]] = {}
    for k in range(8):
        r = await run.m.aim.look_to(Facing(base + 45.0 * k, -5.0), tol_deg=4.0, stepping=False)
        run.keep(r)
        s = await run.snap(F3, DETECTIONS)
        f = s.facing
        if f is None:
            continue
        for d in s.detections or ():
            kind = "bastion" if d.cls.startswith(STRUCTURE_BASTION) else "fortress" if d.cls.startswith(STRUCTURE_FORTRESS) else "warped_forest" if d.cls.startswith(BIOME_WARPED) else None
            if kind is None:
                continue
            yaw = d.world_yaw if d.world_yaw is not None else (f.yaw + (d.yaw_offset_deg or 0.0))
            if kind not in best or d.confidence > best[kind][2]:
                best[kind] = (yaw, d.distance_est, d.confidence)
                run.add_evidence([s.detection_evidence(f"{d.cls} at yaw {yaw:.0f}, about {d.distance_est} blocks")])
    if "bastion" in best:
        res.bastion_yaw, res.bastion_distance, _ = best["bastion"]
    if "fortress" in best:
        res.fortress_yaw, res.fortress_distance, _ = best["fortress"]
    if "warped_forest" in best:
        yaw, dist, _ = best["warped_forest"]
        if dist is not None:
            p = bearing_point(here, yaw, dist)
            res.warped_forest = (p.x, p.y, p.z)
        else:
            res.warped_forest_yaw = yaw  # a bearing only: no distance, no position


async def _read_counter(run: NetherRun, res: ProbeResult) -> None:
    samples = []
    for i in range(run.ncfg.counter_reads):
        if i:
            await run.mc.wait(run.ncfg.counter_read_gap_ticks)
        s = await run.snap(F3)
        v = counter_signal(s.f3)
        samples.append(v)
        if v is not None:
            run.add_evidence([s.evidence(F3, EvidenceKind.COUNTER, f"entity counter b-(M+C) = {v:g}")])
    threshold = run.ncfg.counter_threshold if run.ncfg.counter_threshold is not None else run.nf.counter_threshold
    reading = classify_counter(samples, threshold, run.ncfg.counter_partial_floor)
    res.counter, res.counter_class = reading.signal, reading.klass


async def _counter_bearing(run: NetherRun, res: ProbeResult) -> None:
    """Narrow the FOV, sweep the yaw and take the peak of ``E: a`` as the bastion bearing."""
    fov_set = False
    if run.mc.pause_tier:
        r = await run.m.settings.set_fov(int(client_profile(run.mc).fov_alignment))
        run.keep(r)
        fov_set = r.ok
    try:
        r = await run.m.look.sweep(entities_rendered, step_deg=run.ncfg.sweep_step_deg, span_deg=360.0, fov="alignment" if fov_set else None, pitch=0.0)
        run.keep(r)
        if r.ok and res.bastion_yaw is None:
            res.bastion_yaw = float(r.data["peak_yaw"])
    finally:
        if fov_set:
            run.keep(await run.m.settings.set_fov(int(client_profile(run.mc).fov_normal)))


async def _read_share(run: NetherRun, settle: int = 2) -> float | None:
    """Wait ``settle`` ticks and read the chart's spawner share (None: not on the slice)."""
    await run.mc.wait(settle)
    s = await run.snap()
    share = pie_spawner_share(s.value(ObsChannel.PIE_CHART), run.ncfg.pie_spawner_entry)
    if share is not None:
        run.add_evidence([s.evidence(ObsChannel.PIE_CHART, EvidenceKind.COUNTER, f"pie chart {run.ncfg.pie_spawner_entry}: {share:g}%")])
    return share


def border_step(pos: Vec3, dx: int, dz: int) -> Vec3:
    """Just across the chunk border(s) from ``pos`` in the direction (dx, dz) (each -1, 0 or 1)."""
    cx, cz = math.floor(pos.x / 16.0), math.floor(pos.z / 16.0)
    x = pos.x if dx == 0 else ((cx + 1) * 16 + 0.5 if dx > 0 else cx * 16 - 0.5)
    z = pos.z if dz == 0 else ((cz + 1) * 16 + 0.5 if dz > 0 else cz * 16 - 0.5)
    return Vec3(x, pos.y, z)


def _step_directions() -> list[tuple[int, int, float]]:
    """(dx, dz, yaw) of the four cardinal border steps, then the four diagonals."""
    cardinals = [(h.dx, h.dz, h.yaw) for h in (Heading.SOUTH, Heading.WEST, Heading.NORTH, Heading.EAST)]
    diagonals = [(dx, dz, math.degrees(math.atan2(-dx, dz))) for dx in (1, -1) for dz in (1, -1)]
    return cardinals + diagonals


async def _pie_ray(run: NetherRun, res: ProbeResult) -> None:
    """With the spawner entry showing: narrow the render distance, then step across chunk
    borders until it comes back (the bearing). Restores the render distance and the borders."""
    body = run.ctx.body
    chords = set(body.capabilities.chords)
    if not {Chord.F3_F, Chord.F3_SHIFT_F} <= chords:
        run.note("no render-distance chords on this body: the spawner is in range, bearing not stepped")
        return
    settle = run.ncfg.pie_settle_ticks
    net = 0  # render-distance presses still to undo (negative: lowered)
    borders = False
    _, start = await run.position()
    try:
        for _ in range(run.ncfg.pie_drop_chunks):
            await body.press_chord(Chord.F3_SHIFT_F)
            net -= 1
        if (await _read_share(run, settle) or 0.0) > 0.0:
            run.note(f"the spawner entry stays at {run.ncfg.pie_drop_chunks} chunks less render distance: it is near, no bearing stepped")
            res.found.append("spawner_near")
            return
        for _ in range(run.ncfg.pie_raise_chunks):
            await body.press_chord(Chord.F3_F)
            net += 1
        if (await _read_share(run, settle) or 0.0) > 0.0:
            run.note("the spawner entry is back without a border step: no bearing")
            return
        if Chord.F3_G in chords:
            await body.press_chord(Chord.F3_G)
            borders = True
        for dx, dz, yaw in _step_directions():
            goal = border_step(start, dx, dz)
            r = await run.m.move.walk_to(goal, 0.3)  # the primitive sneaks near edges itself
            run.keep(r)
            share = await _read_share(run, settle) if r.ok else None
            back = await run.m.move.walk_to(start, 0.4)
            run.keep(back)
            if not back.ok and back.reason in ("core.death", "motor.f3_unreadable"):
                raise SkillFailure.from_motor(back, partial=bool(run.evidence))
            if share is not None and share > 0.0:
                res.spawner_yaw = yaw
                run.note(f"pie-ray: the spawner entry came back across the border at yaw {yaw:g}")
                return
            if not r.ok:
                run.note(f"pie-ray: no step across the border ({dx},{dz}): {r.reason}")
    finally:
        if borders:
            await body.press_chord(Chord.F3_G)
        while net < 0:
            await body.press_chord(Chord.F3_F)
            net += 1


async def _pie(run: NetherRun, res: ProbeResult) -> None:
    """Shift+F3, descend to blockEntities, read the spawner share (then the pie-ray for its
    bearing when it shows), close the chart."""
    body = run.ctx.body
    if Chord.SHIFT_F3 not in body.capabilities.chords:
        run.note("no pie-chart chord on this body")
        return
    await run.mc.ensure_running()
    await body.press_chord(Chord.SHIFT_F3)
    try:
        for name in run.ncfg.pie_descend:
            await run.mc.wait(2)
            s = await run.snap()
            idx = pie_child_index(s.value(ObsChannel.PIE_CHART), name)
            if idx is None or not 1 <= idx <= 9:
                return
            await body.press_chord(PIE_DIGITS[idx])
        share = await _read_share(run)
        res.spawner_share = share
        if share is not None and share > 0.0:
            await _pie_ray(run, res)
    finally:
        await body.press_chord(Chord.SHIFT_F3)


async def probe(run: NetherRun, *, use_pie: bool | None = None) -> ProbeResult:
    """One probe at the current position (see the module docstring); proposes what it found.
    ``use_pie`` overrides the config's ``use_pie_chart``."""
    s, here = await run.position()
    res = ProbeResult(position=(here.x, here.y, here.z))
    await _turn_round(run, res, here)
    await _read_counter(run, res)
    if res.counter_class is CounterClass.LOADED:
        await _counter_bearing(run, res)
    pie = run.ncfg.use_pie_chart if use_pie is None else use_pie
    if pie and res.fortress_yaw is None:
        await _pie(run, res)
    s = await run.snap(F3)
    f3 = s.f3
    if f3 is not None and f3.biome is not None and WARPED_BIOME_ID in f3.biome and s.position is not None:
        res.warped_forest = (s.position.x, s.position.y, s.position.z)
    _record(run, s, here, res)
    return res


def _record(run: NetherRun, s, here: Vec3, res: ProbeResult) -> None:  # noqa: ANN001 - a motor Snapshot
    if res.bastion_yaw is not None:
        method = "detection" if res.bastion_distance is not None else "entity_counter"
        dist = res.bastion_distance or run.ncfg.bastion_distance_default
        conf = 0.6 if method == "detection" else 0.3
        p = bearing_point(here, res.bastion_yaw, dist)
        eid = run.propose(s, CoordKind.BASTION, p, confidence=conf, attrs={"bearing_yaw": round(res.bastion_yaw, 1), "from": [round(here.x, 1), round(here.z, 1)], "method": method, "signal": res.counter, "bastion_type": "unknown"})
        run.publish(StructureSignal(skill=run.name, structure="bastion", method=method, from_pos=(here.x, here.y, here.z), bearing_yaw=res.bastion_yaw, distance_est=res.bastion_distance, signal=res.counter, confidence=conf, entry_id=eid))
        res.found.append("bastion")
    if res.fortress_yaw is not None:
        dist = res.fortress_distance or run.ncfg.bastion_distance_default
        p = bearing_point(here, res.fortress_yaw, dist)
        eid = run.propose(s, CoordKind.FORTRESS, p, confidence=0.6, attrs={"bearing_yaw": round(res.fortress_yaw, 1), "from": [round(here.x, 1), round(here.z, 1)], "method": "detection"})
        run.publish(StructureSignal(skill=run.name, structure="fortress", method="detection", from_pos=(here.x, here.y, here.z), bearing_yaw=res.fortress_yaw, distance_est=res.fortress_distance, confidence=0.6, entry_id=eid))
        res.found.append("fortress")
    elif res.spawner_share:
        run.publish(StructureSignal(skill=run.name, structure="spawner", method="pie_chart", from_pos=(here.x, here.y, here.z), bearing_yaw=res.spawner_yaw, distance_est=None, signal=res.spawner_share, confidence=0.3))
        res.found.append("spawner_signal")
    if res.warped_forest is not None:
        wf = Vec3(*res.warped_forest)
        exact = wf.horizontal_distance(here) < 1.0
        eid = run.propose(s, CoordKind.WARPED_FOREST, wf, confidence=0.9 if exact else 0.5, attrs={"method": "biome_line" if exact else "detection"})
        run.publish(StructureSignal(skill=run.name, structure="warped_forest", method="biome_line" if exact else "detection", from_pos=(here.x, here.y, here.z), bearing_yaw=None, distance_est=None if exact else wf.horizontal_distance(here), confidence=0.9 if exact else 0.5, entry_id=eid))
        res.found.append("warped_forest")
    elif res.warped_forest_yaw is not None:
        # seen without a distance: a bearing for the search, never a coordinate-book position
        run.publish(StructureSignal(skill=run.name, structure="warped_forest", method="detection", from_pos=(here.x, here.y, here.z), bearing_yaw=res.warped_forest_yaw, distance_est=None, confidence=0.3))
        res.found.append("warped_forest_bearing")
    run.data.setdefault("probes", []).append({"pos": [round(v, 1) for v in res.position], "counter": res.counter, "class": res.counter_class.value, "found": list(res.found)})


def entry_point(run: NetherRun, here: Vec3) -> Vec3:
    """The Nether portal the search radiates from (the latest one recorded), else here."""
    entries = run.view.coords.query(CoordKind.NETHER_PORTAL, Dimension.NETHER)
    if entries:
        e = min(entries, key=lambda e: e.pos.horizontal_distance(here))
        return e.pos
    return here


class SearchParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_points: int | None = Field(None, ge=1, le=64)
    want: str = Field("any", pattern="^(any|bastion|fortress|both)$")
    use_pie: bool | None = None


def _done(want: str, found: set[str]) -> bool:
    if want == "any":
        return bool(found & {"bastion", "fortress"})
    if want == "both":
        return {"bastion", "fortress"} <= found
    return want in found


async def _search(run: NetherRun, p: SearchParams) -> Outcome:
    await run.require_nether()
    s, here = await run.position()
    entry = entry_point(run, here)
    calc = nether_quadrant_search_order(run.ctx.facts, entry_x=entry.x, entry_z=entry.z)
    quads = quadrants_from_calc(calc.value)
    points = probe_points((here.x, here.z), quads, run.ncfg.probe_step_blocks, max_points=p.max_points or run.ncfg.max_probe_points)
    found: set[str] = set()
    searched: set[str] = set()
    probes = 0
    skipped = 0
    for qname, (x, z) in points:
        if probes:
            try:
                await travel(run, Vec3(x, here.y, z), stop_blocks=4.0)
            except SkillFailure as f:
                if f.reason in ("core.death", "motor.took_damage", "motor.fell"):
                    raise
                run.note(f"probe point {x:.0f},{z:.0f} not reached: {f.reason}")
                skipped += 1
                continue
        res = await probe(run, use_pie=p.use_pie)
        probes += 1
        found.update(res.found)
        # a quadrant counts as searched only once a probe was actually taken inside it
        px, _, pz = res.position
        searched.update(q.name for q in quads if q.contains(px, pz))
        exhausted = len(searched) >= len(quads) and not (found & {"bastion", "fortress"})
        run.publish(SearchProgress(skill=run.name, quadrants_searched=len(searched), probe_points=probes, exhausted=exhausted, found=tuple(sorted(found))))
        if _done(p.want, found):
            run.data["found"] = sorted(found)
            return run.succeeded(f"found {sorted(found)} after {probes} probe points")
    run.data.update({"found": sorted(found), "quadrants_searched": sorted(searched), "points_skipped": skipped})
    # exhausted only when every inner quadrant really had a probe: a walk cut short by
    # ``max_points`` or by unreachable points is an incomplete search, not an exhausted one
    exhausted = len(searched) >= len(quads) and not (found & {"bastion", "fortress"})
    run.publish(SearchProgress(skill=run.name, quadrants_searched=len(searched), probe_points=probes, exhausted=exhausted, found=tuple(sorted(found))))
    raise SkillFailure("nether.quadrants_exhausted" if exhausted else "nether.no_structure_signal", f"{probes} probe points ({skipped} not reached), quadrants searched {sorted(searched)} of {len(quads)}, found {sorted(found)}", partial=bool(run.evidence))


STRUCTURE_SEARCH = NetherSkill(
    make_spec(
        NAME_SEARCH,
        "Find a bastion or fortress: detector look-round, F3 entity counter + FOV-30 sweep, pie chart tie-break, ++ quadrant first",
        SearchParams,
        6000,
        36_000,
        tags=("lava_adjacent",),
        risk=RiskClass.LOW,
        phases=("nether_search", "pearls", "fortress"),
        preconditions=(IN_NETHER,),
        milestones=("nether.bastion_bearing", "nether.fortress_bearing", "nether.warped_forest_recorded"),
    ),
    _search,
)


class StepOutParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_blocks: int | None = Field(None, ge=16, le=2000)
    axis: str | None = Field(None, pattern="^(x|z)$")
    sign: int | None = Field(None, ge=-1, le=1)


async def _step_out(run: NetherRun, p: StepOutParams) -> Outcome:
    await run.require_nether()
    s, here = await run.position()
    entry = entry_point(run, here)
    step = float(p.step_blocks or run.nf.region_size)
    heading, target = step_out_target(here, entry, step, p.axis, p.sign if p.sign else None)  # type: ignore[arg-type]
    if p.axis is None and not p.sign:
        # spatial memory (commander.spatial_memory; None when off): avoid a known-unsafe heading or explored ground
        from rsg.worldmodel.spatial import step_out_override

        alt = step_out_override(run.ctx.extras, (here.x, here.z), heading.yaw, (target.x, target.z), (entry.x, entry.z))
        if alt is not None:
            h2 = Heading.parse(alt[0])
            heading, target = step_out_target(here, entry, step, "x" if h2.dx else "z", h2.dx or h2.dz)
            run.note(f"step-out {heading.name.lower()}: {alt[1]} (spatial memory)")
    final = await travel(run, target, stop_blocks=6.0)
    s, final = await run.position()
    run.add_evidence([s.f3_evidence(f"stepped {heading.name.lower()} to {final.x:.0f},{final.z:.0f}")])
    res = await probe(run)
    run.publish(SearchProgress(skill=run.name, quadrants_searched=0, probe_points=1, exhausted=not (set(res.found) & {"bastion", "fortress"}), found=tuple(sorted(res.found))))
    run.data.update({"heading": heading.name.lower(), "found": list(res.found)})
    return run.succeeded(f"one region {heading.name.lower()}; found {res.found or 'nothing'}")


SEARCH_STEP_OUT = NetherSkill(
    make_spec(
        NAME_STEP_OUT,
        "Step one Nether region (432 blocks) outward along one axis and probe again (quadrants exhausted fallback)",
        StepOutParams,
        12_000,
        48_000,
        tags=("lava_adjacent",),
        risk=RiskClass.MEDIUM,
        phases=("nether_search",),
        preconditions=(IN_NETHER,),
    ),
    _step_out,
)

__all__ = ["ProbeResult", "SEARCH_STEP_OUT", "STRUCTURE_SEARCH", "SearchParams", "StepOutParams", "border_step", "entry_point", "probe"]

