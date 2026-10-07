"""The skill side of the Claude vision spotter: look, pause, ask, aim, verify.

The spotter (``ctx.extras["vision_advisor"]``, :class:`rsg.vision_advisor.VisionAdvisor`) is
asked FIRST; the scripted finders (crosshair sweeps, hazard-channel sweeps) run only when it is
absent, unavailable (no login, usage limit, cooling down, realtime tier), out of budget for
this decision, or its answer was invalid. One search:

1. **Look.** The camera turns through ``views`` headings (four by default: about 360 degrees at
   the 16:10 FOV) at the goal's pitch with plain closed-loop looks (no pause per turn); each
   capture's frame is taken with the F3 facing read from the SAME capture (frame id matched).
2. **Ask.** The world is paused (``THINK_VISION``) and ONE spot call sends all views: Claude
   returns targets of the requested classes plus walkable waypoints and hazards (pits, edges).
3. **Aim.** Each target pixel becomes an absolute look direction through the camera model and
   the frame's own facing; ``look_to`` turns there (closed loop on F3). A body that can aim at
   screen pixels uses ``aim_at_screen`` when the view's facing was unknown.
4. **Verify.** The F3 targeted block (or fluid) must be one of the wanted ids within the radius;
   a few fine look offsets around the point are tried before giving up on a target. Only a
   verified cell is returned. A target the ray cannot reach (too far, behind leaves) is a lead:
   the search walks toward it (bounded) and asks again while the decision's budget lasts.

Waypoints become the exploration heading (:func:`vision_explore_heading`): when nothing is in
view, ``explore_leg`` walks toward the most promising waypoint away from reported hazards
instead of a blind cardinal leg, after a path check (:meth:`VisionAdvisor.assess`) when hazards
were reported near that heading. Lava for the portal cast: :func:`vision_find_lava` (verified on
the F3 targeted-fluid line; far lava becomes a walking cue).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from rsg.core.clock import PauseReason
from rsg.core.errors import Unavailable
from rsg.core.evidence import Evidence
from rsg.core.ruleset import TimingTier
from rsg.core.units import BlockPos, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3
from rsg.motor.sense import Snapshot
from rsg.skills.survival.base import SkillFailure

from .base import FieldRun

VISION_EXTRA = "vision_advisor"
SPOTTER_EXTRA = "vision_spotter"  # the same advisor as the runner installs it for the skill picker
DEATHLY = frozenset({"core.death", "motor.took_damage", "motor.fell", "motor.f3_unreadable"})
REFINE_OFFSETS: tuple[tuple[float, float], ...] = ((0.0, 1.5), (0.0, -1.5), (1.5, 0.0), (-1.5, 0.0), (0.0, 3.0), (0.0, -3.0))
"""Fine look offsets (yaw, pitch degrees) tried round a target whose exact pixel missed the block."""
LEAD_MIN_BLOCKS = 4.0
LEAD_MAX_BLOCKS = 24.0
LEAD_DEFAULT_BLOCKS = 10.0
HAZARD_CONE_DEG = 30.0
HAZARD_NEAR_BLOCKS = 14.0
EYE_ABOVE_GROUND = 1.62


# --- goals for block ids ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BlockGoal:
    text: str
    classes: tuple[Any, ...]  # TargetClass values
    pitch: float  # view pitch for the ring of views (F3: positive looks down)


def goal_for_ids(ids: Iterable[str]) -> BlockGoal | None:
    """The spotter goal for a block search, or None for blocks it has no class for (chests ...)."""
    from rsg.vision_advisor import TargetClass as T

    want = {i.split(":", 1)[-1] for i in ids}
    if want and all(w.endswith("_log") or w.endswith("_wood") for w in want):
        return BlockGoal("Find tree trunks (log blocks) the player can walk to and chop. Nearest and most reachable first.", (T.TREE_TRUNK,), -5.0)
    if want and all(w.endswith("_ore") for w in want):
        kinds = ", ".join(sorted(w.removesuffix("_ore").removeprefix("deepslate_").removeprefix("nether_") for w in want))
        return BlockGoal(f"Find ore blocks of these kinds: {kinds}. Report the ore type as subtype.", (T.ORE,), 20.0)
    if want and want <= {"stone", "cobblestone", "andesite", "diorite", "granite"}:
        return BlockGoal("Find exposed natural stone the player can reach and mine (hillsides, cliffs, cave walls, ravine walls).", (T.STONE, T.CAVE_OPENING), 15.0)
    if want == {"gravel"}:
        return BlockGoal("Find gravel blocks the player can reach.", (T.GRAVEL,), 20.0)
    return None


# --- the advisor in this call -------------------------------------------------------------------------------------------


def advisor_of(run: FieldRun) -> Any | None:
    """The run's vision advisor when it can be asked now (else None: use the scripted finders)."""
    adv = run.ctx.extras.get(VISION_EXTRA) or run.ctx.extras.get(SPOTTER_EXTRA)
    if adv is None or not hasattr(adv, "spot") or getattr(adv, "frames", None) is None:
        return None
    if adv.unavailable() is not None:
        return None
    if run.mc.tier is TimingTier.REALTIME and not adv.config.allow_realtime:
        return None
    if adv.calls_left(decision_key(run)) <= 0:
        return None
    return adv


def decision_key(run: FieldRun) -> str:
    return f"skill:{run.ctx.call.call_id}"


def _memory(run: FieldRun) -> dict[str, Any]:
    mem = run.__dict__.get("_vision_memory")
    if mem is None:
        mem = {}
        run.__dict__["_vision_memory"] = mem
    return mem


def state_of(run: FieldRun, s: Snapshot) -> dict[str, Any]:
    """The parsed state shown to the spotter beside the frames (data; never instructions)."""
    out: dict[str, Any] = {"skill": run.ctx.call.skill}
    if s.position is not None:
        out["feet"] = [round(s.position.x, 1), round(s.position.y, 1), round(s.position.z, 1)]
    if s.dimension is not None:
        out["dimension"] = s.dimension.value
    if s.health is not None:
        out["health"] = s.health
    held = s.held_item
    if held:
        out["held"] = held
    t = run.day_time()
    if t is not None:
        out["day_time"] = t
    return out


def _fov(run: FieldRun, s: Snapshot, frame: Any = None) -> float:
    """The vertical FOV of this capture: perception's reading, else the FOV the body stamped into
    the frame (``perception.fov_deg``: the slider value it last declared), else what the run's
    ``set_fov`` left in force / the run's client profile (110 by default, not 70)."""
    from rsg.motor.primitives.aim import vertical_fov
    from rsg.perception.vision.hints import META_FOV

    if s.fov() is None and frame is not None:
        v = (getattr(frame, "meta", None) or {}).get(META_FOV)
        if isinstance(v, (int, float)) and 1.0 <= float(v) < 179.0:
            return float(v)
    return vertical_fov(run.mc, s)


def _cardinal(yaw: float) -> str:
    names = ("south", "southwest", "west", "northwest", "north", "northeast", "east", "southeast")
    return names[int(((wrap_degrees(yaw) % 360.0) + 22.5) // 45.0) % 8]


async def capture_view(run: FieldRun, adv: Any, label: str = "") -> tuple[Snapshot, Any] | None:
    """A capture with the world running and its frame (matched by frame id), with that capture's
    F3 facing and the FOV attached. None when no frame matches (two tries)."""
    await run.mc.ensure_running()  # only our own move-pause-check pause is resumed; a foreign pause stops the primitive
    for _ in range(2):
        s = await run.snap(F3)
        frame = adv.frame_for(s.obs.frame_id)
        if frame is not None:
            f = s.facing
            note = label or (f"facing yaw {f.yaw:.0f} ({_cardinal(f.yaw)}), pitch {f.pitch:.0f}" if f is not None else "facing unknown")
            return s, frame.with_view(f, _fov(run, s, frame), note)
    run.trace("vision: no frame matches the capture")
    return None


async def quick_ring(run: FieldRun, adv: Any, s0: Snapshot, base: float, pitch: float, views: int) -> list[tuple[Snapshot, Any]] | None:
    """The ring through the instant sweep (:func:`rsg.motor.sweep.quick_sweep`: world frozen in
    TRAINING, one exact turn and one frame per view, F3 read on the stored frames afterwards).
    None when the run has no quick-view port or the provider cannot wrap stored frames (the
    closed-loop ring runs)."""
    from rsg.motor.sweep import quick_port, quick_sweep, ring

    wrap = getattr(getattr(adv, "frames", None), "from_frame", None)
    if quick_port(run.mc) is None or not callable(wrap) or s0.facing is None:
        return None
    sw = await quick_sweep(run.mc, ring(base, pitch, views), channels=(F3,), start=s0.facing)
    if sw is None:
        return None
    out: list[tuple[Snapshot, Any]] = []
    for v in sw.views:
        vf = wrap(v.frame)
        if vf is None or v.snap is None:
            continue
        f = v.facing
        out.append((v.snap, vf.with_view(f, _fov(run, v.snap, vf), f"facing yaw {f.yaw:.0f} ({_cardinal(f.yaw)}), pitch {f.pitch:.0f}")))
    run.last_facing = None
    run.trace(f"vision ring: {len(sw.views)} views in {sw.turn_s * 1000:.0f} ms ({'frozen' if sw.frozen else 'running'}), read in {sw.analyse_s * 1000:.0f} ms")
    return out


async def capture_ring(run: FieldRun, adv: Any, *, pitch: float, views: int = 4) -> list[tuple[Snapshot, Any]]:
    """Frames at ``views`` headings (from the current yaw, clockwise) at ``pitch``."""
    s0, _ = await run.feet()
    base = s0.facing.yaw if s0.facing is not None else 0.0
    quick = await quick_ring(run, adv, s0, base, pitch, views)
    if quick is not None:
        return quick
    out: list[tuple[Snapshot, Any]] = []
    for k in range(max(1, views)):
        yaw = wrap_degrees(base + k * 360.0 / max(1, views))
        cur = s0.facing if k == 0 else None
        if cur is None or abs(cur.pitch - pitch) > 2.0:
            r = await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=3.0, stepping=False)
            if not r.ok:
                run.keep(r)
                if r.reason in DEATHLY:
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                continue
        v = await capture_view(run, adv)
        if v is not None:
            out.append(v)
    run.last_facing = None
    return out


async def think_spot(run: FieldRun, adv: Any, goal: Any, views: Sequence[Any]) -> Any:
    """One spot call with the world paused (pause tier). A pause that cannot be confirmed means
    no call (the scripted finders run); a resume that cannot be confirmed stops the skill."""
    from rsg.vision_advisor import SpotResult, SpotStatus

    s = run.mc.last
    state = state_of(run, s) if s is not None else None
    try:
        async with run.ctx.pause.think(PauseReason.THINK_VISION):
            return await adv.spot(goal, list(views), state=state, decision_key=decision_key(run))
    except Unavailable as exc:
        if run.ctx.clock.paused:
            raise SkillFailure("motor.pause_unconfirmed", f"vision think pause: {exc}") from exc
        return SpotResult(SpotStatus.UNAVAILABLE, detail=f"pause unconfirmed: {exc}"[:200])


async def think_assess(run: FieldRun, adv: Any, view: Any, question: str, point: tuple[float, float] | None) -> Any:
    from rsg.vision_advisor import Answer, Assessment, SpotStatus

    s = run.mc.last
    try:
        async with run.ctx.pause.think(PauseReason.THINK_VISION):
            return await adv.assess(view, question, point=point, state=state_of(run, s) if s is not None else None, decision_key=decision_key(run))
    except Unavailable as exc:
        if run.ctx.clock.paused:
            raise SkillFailure("motor.pause_unconfirmed", f"vision think pause: {exc}") from exc
        return Assessment(Answer.UNSURE, status=SpotStatus.UNAVAILABLE, detail=str(exc)[:200])


# --- aiming at a target ---------------------------------------------------------------------------------------------------


async def aim_at_target(run: FieldRun, t: Any, *, last_view: int | None = None) -> Snapshot | None:
    """Turn the crosshair onto target ``t``; the snapshot after the turn (None when it could not aim)."""
    if t.world is not None:
        r = await run.m.aim.look_to(t.world, tol_deg=0.75, stepping=False)
        run.last_facing = None
        if not r.ok:
            run.keep(r)
            if r.reason in DEATHLY:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            return None
        return await run.snap(F3)
    caps = run.mc.body.capabilities
    if caps.aim_at_screen and last_view is not None and t.view == last_view:
        # the view's facing was unknown: the camera has not turned since that capture, so the
        # body's own pixel aim applies (open loop; the F3 line below verifies the result)
        await run.mc.ensure_running()
        pr = await run.mc.body.aim_at_screen(t.x, t.y)
        if not getattr(pr, "ok", False):
            return None
        return await run.snap(F3)
    return None


def _cell_ok(cell: BlockPos, near: Vec3 | None, radius: float) -> bool:
    return near is None or Vec3(cell.x + 0.5, cell.y, cell.z + 0.5).horizontal_distance(near) <= radius


async def verify_block(run: FieldRun, t: Any, want: set[str], *, near: Vec3 | None, radius: float, last_view: int | None) -> tuple[BlockPos | None, str | None]:
    """Aim at ``t`` and read the F3 targeted block; ``(cell, None)`` when it is a wanted block,
    else ``(None, what was hit)``. Fine offsets round the point are tried before giving up."""
    from .common import scan_turn

    s = await aim_at_target(run, t, last_view=last_view)
    if s is None:
        return None, None
    hit: str | None = None
    tries: list[Snapshot | None] = [s]
    base = s.facing
    for k in range(len(REFINE_OFFSETS) + 1):
        cur = tries[-1]
        if cur is not None:
            tb, tid = cur.targeted_block, cur.targeted_block_id
            if tb is not None and tid in want and _cell_ok(tb, near, radius):
                run.add_evidence([cur.f3_evidence(f"vision spot verified: {tid} at {tb.x},{tb.y},{tb.z} ({t.label()})")])
                return tb, None
            if hit is None and tid is not None:
                hit = tid
        if k == len(REFINE_OFFSETS) or base is None:
            break
        dy, dp = REFINE_OFFSETS[k]
        tries.append(await scan_turn(run, Facing(wrap_degrees(base.yaw + dy), max(-90.0, min(90.0, base.pitch + dp)))))
    return None, hit


# --- block search ------------------------------------------------------------------------------------------------------


@dataclass
class VisionSearch:
    """What a spotter-led search found. ``answered`` False never happens here (None is returned)."""

    cells: list[BlockPos] = field(default_factory=list)
    candidates: int = 0  # wanted-class targets the spotter reported
    leads: list[Vec3] = field(default_factory=list)  # unverified targets as walking points
    heading: float | None = None  # yaw of the best waypoint (exploration)
    hazards: list[tuple[float, float | None]] = field(default_factory=list)  # (yaw, distance estimate) of pits / edges / lava
    calls: int = 0
    trust_negative: bool = True

    @property
    def saw_none(self) -> bool:
        """The spotter looked all round and reported nothing of the wanted classes."""
        return self.calls > 0 and self.candidates == 0 and not self.cells


def _lead_point(feet: Vec3, t: Any) -> Vec3 | None:
    if t.world is None:
        return None
    d = t.distance_blocks if t.distance_blocks is not None else LEAD_DEFAULT_BLOCKS
    d = max(LEAD_MIN_BLOCKS, min(LEAD_MAX_BLOCKS, float(d)))
    hx, hz = t.world.horizontal_direction()
    return Vec3(feet.x + hx * d, feet.y, feet.z + hz * d)


def _remember(run: FieldRun, res: Any, feet: Vec3) -> tuple[float | None, list[tuple[float, float | None]]]:
    from rsg.vision_advisor import HAZARD_CLASSES, TargetClass

    hazards = [(t.world.yaw, t.distance_blocks) for t in res.targets if t.cls in HAZARD_CLASSES and t.world is not None]
    heading = best_heading(res.of(TargetClass.WAYPOINT), hazards)
    mem = _memory(run)
    mem["heading"] = heading
    mem["hazards"] = hazards
    mem["at"] = feet
    return heading, hazards


def best_heading(waypoints: Sequence[Any], hazards: Sequence[tuple[float, float | None]]) -> float | None:
    """The yaw of the most confident waypoint not within ``HAZARD_CONE_DEG`` of a near hazard."""

    def blocked(yaw: float) -> bool:
        return any(abs(wrap_degrees(yaw - hy)) < HAZARD_CONE_DEG and (hd is None or hd <= HAZARD_NEAR_BLOCKS) for hy, hd in hazards)

    for w in sorted(waypoints, key=lambda t: -t.confidence):
        if w.world is not None and not blocked(w.world.yaw):
            return w.world.yaw
    return None


async def vision_find_blocks(run: FieldRun, ids: Iterable[str], *, near: Vec3 | None = None, radius: float = 32.0, enough: int = 1, views: int = 4, max_aims: int = 4, approach_legs: int = 1) -> VisionSearch | None:
    """Spotter-led search for blocks of ``ids``; None when the spotter cannot be used or did not
    answer (the caller runs its scripted finder). Verified cells nearest the player first."""
    from rsg.vision_advisor import SpotGoal, TargetClass

    want = set(ids)
    bg = goal_for_ids(want)
    if bg is None:
        return None
    adv = advisor_of(run)
    if adv is None:
        return None
    out = VisionSearch(trust_negative=bool(adv.config.trust_negative))
    legs_left = approach_legs
    while True:
        ring = await capture_ring(run, adv, pitch=bg.pitch, views=views)
        if not ring:
            return out if out.calls else None
        if len(ring) < views:
            # a heading could not be captured: "none seen" no longer means none all round, so an
            # empty answer must not skip the scripted sweep
            out.trust_negative = False
        goal = SpotGoal(
            text=bg.text + " Also mark up to two waypoints toward where more of them are likely (if none is in view), and any pit or cliff edge near the player.",
            classes=(*bg.classes, TargetClass.WAYPOINT, TargetClass.PIT, TargetClass.CLIFF_EDGE),
            key=f"blocks:{','.join(sorted(want))}",
            max_targets=adv.config.max_targets,
        )
        res = await think_spot(run, adv, goal, [f for _, f in ring])
        if not res.answered:
            run.trace(f"vision search for {sorted(want)}: {res.status.value} ({res.detail}); scripted finder")
            return out if out.calls else None
        out.calls += 1
        _, feet = await run.feet()
        out.heading, out.hazards = _remember(run, res, feet)
        wanted = sorted(res.of(*bg.classes), key=lambda t: (-t.confidence, t.distance_blocks if t.distance_blocks is not None else 1e9))
        out.candidates += len(wanted)
        run.note(f"vision: {len(wanted)} candidate(s) for {sorted(want)} in {len(ring)} views ({res.summary(4)})")
        leads: list[Any] = []
        for i, t in enumerate(wanted[:max_aims]):
            # a pixel aim (view facing unknown) is valid only before the camera first turns
            cell, hit = await verify_block(run, t, want, near=near, radius=radius, last_view=len(ring) - 1 if i == 0 else None)
            if cell is not None:
                if cell not in out.cells:
                    out.cells.append(cell)
                if len(out.cells) >= enough:
                    break
            else:
                run.trace(f"vision target {t.label()} not verified (hit {hit})")
                leads.append(t)
        if out.cells or not leads or legs_left <= 0 or adv.calls_left(decision_key(run)) <= 0:
            break
        legs_left -= 1
        _, feet = await run.feet()
        lead = next((p for p in (_lead_point(feet, t) for t in leads) if p is not None), None)
        if lead is None:
            break
        out.leads.append(lead)
        from .common import approach

        try:
            await approach(run, lead, tol=2.5)
        except SkillFailure as f:
            if f.reason in DEATHLY:
                raise
            run.note(f"vision lead at {lead.x:.0f},{lead.z:.0f} unreachable ({f.reason})")
            break
    _, feet = await run.feet()
    out.cells.sort(key=lambda c: Vec3(c.x + 0.5, c.y + 0.5, c.z + 0.5).distance(feet))
    return out


# --- exploration heading ------------------------------------------------------------------------------------------------


async def vision_explore_heading(run: FieldRun, purpose: str | None = None, *, leg_blocks: float = 16.0) -> float | None:
    """A heading to explore toward when nothing wanted is in view: the waypoint the last search
    reported (when taken from about here), else a fresh look all round. Hazards near the heading
    trigger a path check; a "yes, hazard" answer drops the heading. None: walk the coded legs."""
    from rsg.vision_advisor import SpotGoal, TargetClass

    _, feet = await run.feet()
    mem = _memory(run)
    heading: float | None = None
    hazards: list[tuple[float, float | None]] = []
    at = mem.get("at")
    if mem.get("heading") is not None and isinstance(at, Vec3) and at.horizontal_distance(feet) < 3.0:
        heading, hazards = mem.pop("heading"), list(mem.get("hazards") or [])
    else:
        adv = advisor_of(run)
        if adv is None:
            return None
        ring = await capture_ring(run, adv, pitch=5.0)
        if not ring:
            return None
        what = purpose or "the resources the run needs (trees, exposed stone, villages)"
        goal = SpotGoal(
            text=f"Nothing useful is close. Choose where to walk to find {what}: mark up to three waypoints on safe, walkable ground in the most promising directions, and every pit, cliff edge or lava near the player.",
            classes=(TargetClass.WAYPOINT, TargetClass.PIT, TargetClass.CLIFF_EDGE, TargetClass.LAVA, TargetClass.WATER),
            key=f"explore:{what}",
            max_targets=adv.config.max_targets,
        )
        res = await think_spot(run, adv, goal, [f for _, f in ring])
        if not res.answered:
            return None
        heading, hazards = _remember(run, res, feet)
        mem.pop("heading", None)
    if heading is None:
        return None
    if any(abs(wrap_degrees(heading - hy)) < 2 * HAZARD_CONE_DEG for hy, _ in hazards):
        clear = await vision_path_clear(run, heading, leg_blocks)
        if clear is False:
            run.note(f"vision: heading {heading:.0f} rejected by the path check")
            return None
    run.note(f"vision: exploring toward yaw {heading:.0f} ({_cardinal(heading)})")
    return heading


async def vision_path_clear(run: FieldRun, yaw: float, distance: float) -> bool | None:
    """Ask whether the straight walk ``distance`` blocks along ``yaw`` crosses a drop, deep water
    or lava. True / False when answered, None when it could not be asked (unknown)."""
    adv = advisor_of(run)
    if adv is None:
        return None
    r = await run.m.aim.look_to(Facing(yaw, 15.0), tol_deg=3.0, stepping=False)
    run.last_facing = None
    if not r.ok:
        run.keep(r)
        return None
    v = await capture_view(run, adv)
    if v is None:
        return None
    s, frame = v
    point = _path_point(run, s, frame, yaw, distance)
    a = await think_assess(
        run,
        adv,
        frame,
        "Walking straight ahead from the player's position to the ground at the magenta ring: is there a drop of three or more blocks, a ravine, a hole, deep water or lava on that path?",
        point,
    )
    if not a.answered or a.answer.value == "unsure":
        return None
    return not a.yes


def _path_point(run: FieldRun, s: Snapshot, frame: Any, yaw: float, distance: float) -> tuple[float, float] | None:
    from rsg.perception.detector.camera import CameraModel

    if s.position is None or frame.facing is None or frame.fov_deg is None:
        return None
    hx, hz = Facing(yaw, 0.0).horizontal_direction()
    p = Vec3(s.position.x + hx * distance, s.position.y, s.position.z + hz * distance)
    w, h = frame.size
    proj = CameraModel(w, h, float(frame.fov_deg)).project_point(run.mc.eye(s.position), frame.facing, p)
    if proj is None or not frame.in_frame(proj[0], proj[1]):
        return None
    return proj[0], proj[1]


# --- lava -----------------------------------------------------------------------------------------------------------------


@dataclass
class LavaSight:
    cells: set[BlockPos] = field(default_factory=set)
    cues: list[Vec3] = field(default_factory=list)
    views: int = 0
    evidence: list[Evidence] = field(default_factory=list)


async def vision_find_lava(run: FieldRun, *, pitch: float = 20.0, views: int = 4, max_aims: int = 6) -> LavaSight | None:
    """Spotter-led lava search: lava targets aimed at and verified on the F3 targeted-fluid line
    (cells), the rest kept as walking cues (estimated from the model's distance, else from where
    the pixel ray meets the ground). None: the spotter cannot be used / did not answer."""
    from rsg.perception.detector.camera import CameraModel
    from rsg.vision_advisor import SpotGoal, TargetClass

    adv = advisor_of(run)
    if adv is None:
        return None
    ring = await capture_ring(run, adv, pitch=pitch, views=views)
    if not ring:
        return None
    goal = SpotGoal(
        text="Find lava: a lava pool or lava lake on the surface or in a cave or ravine (bright orange-yellow liquid). Point at the lava surface. Also mark any pit or cliff edge near the player.",
        classes=(TargetClass.LAVA, TargetClass.PIT, TargetClass.CLIFF_EDGE),
        key="lava",
        max_targets=adv.config.max_targets,
    )
    res = await think_spot(run, adv, goal, [f for _, f in ring])
    if not res.answered:
        return None
    out = LavaSight(views=len(ring))
    _, feet = await run.feet()
    _remember(run, res, feet)
    lava = sorted(res.of(TargetClass.LAVA), key=lambda t: -t.confidence)
    run.note(f"vision: {len(lava)} lava target(s) ({res.summary(4)})")
    for i, t in enumerate(lava[:max_aims]):
        s = await aim_at_target(run, t, last_view=len(ring) - 1 if i == 0 else None)  # pixel aims: before the first turn only
        fl = s.targeted_fluid if s is not None else None
        if s is not None and fl is not None and "lava" in fl[1]:
            cell = fl[0]
            if cell not in out.cells:
                out.cells.add(cell)
                ev = s.f3_evidence(f"vision spot verified: {fl[1]} at {cell.x},{cell.y},{cell.z}")
                if ev is not None:
                    out.evidence.append(ev)
            continue
        cue: Vec3 | None = None
        if t.world is not None:
            if t.distance_blocks is not None:
                d = max(2.0, min(96.0, float(t.distance_blocks)))
                hx, hz = t.world.horizontal_direction()
                cue = Vec3(feet.x + hx * d, feet.y - 1.0, feet.z + hz * d)
            else:
                view = ring[t.view][1]
                if view.facing is not None and view.fov_deg is not None:
                    w, h = view.size
                    g = CameraModel(w, h, float(view.fov_deg)).ground_point(run.mc.eye(feet), t.x, t.y, view.facing, EYE_ABOVE_GROUND + 1.0)
                    if g is not None and g.horizontal_distance(feet) <= 96.0:
                        cue = g
        if cue is not None and all(q.horizontal_distance(cue) > 4.0 for q in out.cues):
            out.cues.append(cue)
    return out


__all__ = [
    "BlockGoal",
    "LavaSight",
    "VISION_EXTRA",
    "VisionSearch",
    "advisor_of",
    "aim_at_target",
    "best_heading",
    "capture_ring",
    "capture_view",
    "decision_key",
    "goal_for_ids",
    "state_of",
    "think_assess",
    "think_spot",
    "verify_block",
    "vision_explore_heading",
    "vision_find_blocks",
    "vision_find_lava",
    "vision_path_clear",
]
