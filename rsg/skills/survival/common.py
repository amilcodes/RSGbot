"""Shared survival actions on top of the motor primitives.

* inventory reads (:func:`read_inventory`, :func:`known_counts`), threat checks;
* travel: :func:`travel_to` walks in segments with detours and an optional per-segment
  check (the corpse run's despawn clock), :func:`climb_toward` pillars out of a pit when the
  walk is blocked by a wall higher than a jump, :func:`portal_transit` stands in a portal
  until F3 shows the other dimension;
* :func:`collect_items` sweeps the camera for dropped-item detections near a point and walks
  over them;
* :func:`respawn_if_dead` clicks the death screen's respawn button (the supervisor normally
  does it first) and waits for the game view.

Every step is verified from what perception reports afterwards (F3 position and dimension,
detections, the death screen, inventory screen counts).

Sneaking (``gate.edge.sneak_near_edge``): walks leave the choice to the motor primitive, which
sneaks near deep edges and lava. A step that cannot be taken sneaking (up onto a portal's
obsidian, down into a one-block pit, off a pillar top) goes unsneaked only after a fresh F3 +
hazards read shows no lava and no drop deeper than the voluntary-drop limit within the risk
policy's edge margin (:func:`unsneaked_ok`); otherwise it stays sneaked and may fail. No
survival skill therefore carries ``unsneaked_move_near_edge``.

Unknown detections are never "no threat": :func:`threats_within` and :func:`hostiles_in_box`
return ``None`` for an unknown detection channel.
"""

from __future__ import annotations

import math
from typing import Awaitable, Callable

from rsg.core.evidence import EvidenceKind
from rsg.core.observation import Detection, ObsChannel, ScreenType
from rsg.core.units import Dimension, Facing, Vec3, wrap_degrees, yaw_to
from rsg.motor import MotorResult
from rsg.motor.context import F3, MotorContext
from rsg.motor.primitives.move import assess_hazards
from rsg.motor.geometry import estimate_position
from rsg.motor.reflexes.skills import AGGRO_PREFIXES, HOSTILE_PREFIXES
from rsg.motor.sense import Snapshot, keep

from .base import DEADLY, SkillFailure, SurvivalRun
from .items import ItemKey

ITEM_PREFIX = "item."


# --- inventory ---------------------------------------------------------------------------------------------------------


def parse_item_key(text: str) -> ItemKey:
    """``minecraft:potion#fire_resistance`` (the motor GUI key) -> (item, variant)."""
    if "#" in text:
        item, variant = text.split("#", 1)
        return item, variant or None
    return text, None


async def read_inventory(run: SurvivalRun, *, partial_ok: bool = False) -> dict[ItemKey, int]:
    """Open the inventory, read every slot (INVENTORY_READ evidence), close it. Fails if unreadable, unless
    ``partial_ok``: the readable slots' counts are returned as lower bounds (noted on the run)."""
    r = run.require(await run.m.gui.read_full_inventory(partial_ok=partial_ok))
    if r.data.get("complete") is False:
        run.note(f"inventory read with {len(r.data.get('unknown_slots') or ())} unreadable slots (lower bounds)")
    return {parse_item_key(k): int(n) for k, n in dict(r.data.get("counts", {})).items() if int(n) > 0}


def known_counts(run: SurvivalRun) -> dict[ItemKey, int] | None:
    """The verified ledger counts, else None (the hotbar alone cannot establish an inventory)."""
    inv = run.view.inventory
    if not inv.known:
        return None
    return {k: n for k, n in inv.counts().items() if n > 0}


def hotbar_count(snap: Snapshot, item: str, variant: str | None = None) -> int | None:
    return snap.hotbar_count(item, variant)


# --- threats -----------------------------------------------------------------------------------------------------------


def is_threat(d: Detection) -> bool:
    """Hostile mob classes, plus piglins, zombified piglins and endermen tagged ``aggro``."""
    if any(d.cls.startswith(p) for p in HOSTILE_PREFIXES):
        return True
    return any(d.cls.startswith(p) for p in AGGRO_PREFIXES) and "aggro" in d.tags


def threats_within(snap: Snapshot, radius: float) -> list[Detection] | None:
    """Visible threats with a distance estimate within ``radius`` (unknown distances count as
    within). ``None`` when the detection channel is unknown: unknown is never "no threat"."""
    if snap.detections is None:
        return None
    return [d for d in snap.detections if is_threat(d) and (d.distance_est is None or d.distance_est <= radius)]


def hostiles_in_box(snap: Snapshot, center: Vec3, horizontal: float, vertical: float, mc: MotorContext) -> list[Detection] | None:
    """Visible monsters (endermen included: they refuse sleep too) whose estimated position lies
    inside the box; a detection without a position estimate counts (fail closed). ``None`` when
    the detection channel is unknown (callers treat it like a monster in the box)."""
    if snap.detections is None:
        return None
    out = []
    for d in snap.detections:
        if not is_threat(d) and not d.cls.startswith("entity.minecraft.enderman"):
            continue
        p = estimate_position(mc, snap, d)
        if p is None or (abs(p.x - center.x) <= horizontal and abs(p.z - center.z) <= horizontal and abs(p.y - center.y) <= vertical):
            out.append(d)
    return out


# --- travel ------------------------------------------------------------------------------------------------------------

Check = Callable[[Snapshot], Awaitable[None]]
HAZARDS = ObsChannel.HAZARDS


async def unsneaked_ok(run: SurvivalRun, goal: Vec3) -> bool:
    """May the next short move toward ``goal`` go unsneaked? Only on a fresh F3 + hazards read
    with the hazard channel known and neither lava nor a drop deeper than the voluntary-drop
    limit within the risk policy's edge margin (``gate.edge.sneak_near_edge``)."""
    s = await run.snap(F3, HAZARDS)
    pos = s.position
    if pos is None or not s.hazards_known:
        return False
    d = pos.horizontal_distance(goal)
    heading = yaw_to(pos, goal) if d > 1e-6 else (s.facing.yaw if s.facing is not None else 0.0)
    hz = assess_hazards(run.mc, s, pos, heading, reach=min(0.6, max(d, 0.05)))
    return hz.hazards_known and not hz.near_edge and not hz.lava_near


async def step_unsneaked_if_safe(run: SurvivalRun, goal: Vec3, tol: float, *, final_blocks: float = 1.5, **kw: object) -> MotorResult:
    """Walk to ``goal``: the approach with the primitive's own sneaking, the last
    ``final_blocks`` unsneaked when :func:`unsneaked_ok` allows it (a step up onto a portal
    frame, down into a pit), else sneaked as the primitive decides."""
    s, pos = await _pos(run)
    d = pos.horizontal_distance(goal)
    if d > final_blocks + tol:
        r = run.keep(await run.m.move.walk_to(_toward(pos, goal, d - final_blocks), 0.4))
        if not r.ok:
            return r
    sneak = False if await unsneaked_ok(run, goal) else None
    return run.keep(await run.m.move.walk_to(goal, tol, sneak=sneak, **kw))  # type: ignore[arg-type]


async def _pos(run: SurvivalRun) -> tuple[Snapshot, Vec3]:
    s = await run.snap(F3)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown", partial=bool(run.evidence))
    return s, s.position


def _toward(pos: Vec3, target: Vec3, step: float) -> Vec3:
    """A point ``step`` blocks from ``pos`` toward ``target`` (horizontally; ``target`` if closer)."""
    d = pos.horizontal_distance(target)
    if d <= step or d < 1e-6:
        return Vec3(target.x, pos.y, target.z)
    k = step / d
    return Vec3(pos.x + (target.x - pos.x) * k, pos.y, pos.z + (target.z - pos.z) * k)


async def climb_toward(run: SurvivalRun, target: Vec3, item: str | None) -> bool:
    """When a wall too high to jump blocks the way to a higher ``target``, pillar up to its
    level (at most four blocks, never breaking overhead) and step off toward it."""
    if item is None:
        return False
    s, pos = await _pos(run)
    if s.dimension is None or s.dimension is Dimension.END:
        return False  # no pillaring in the End (gate.dragon.never_on_pillar_while_flying)
    rise = math.floor(target.y + 1e-3) - math.floor(pos.y + 1e-3)
    if rise < 1:
        return False
    r = run.keep(await run.m.move.pillar_up(min(rise, 4), item))
    if not r.ok and not r.partial:
        return False
    s, pos = await _pos(run)
    await step_unsneaked_if_safe(run, _toward(pos, target, 1.2), 0.4)
    return True


async def travel_to(
    run: SurvivalRun,
    target: Vec3,
    *,
    tol: float = 0.5,
    check: Check | None = None,
    climb_item: str | None = None,
) -> MotorResult:
    """Walk to ``target`` (x/z) in segments, with side-step detours when blocked.

    ``check(snapshot)`` runs before every segment and may raise :class:`SkillFailure` (the
    corpse run's deadline). Lava, void and deep drops ahead are never walked around blindly:
    they end the walk with the primitive's reason after the detours are spent.
    """
    cfg = run.cfg
    detours = 0
    last: MotorResult | None = None
    for _ in range(400):
        s, pos = await _pos(run)
        if check is not None:
            await check(s)
        dist = pos.horizontal_distance(target)
        if dist <= tol:
            return MotorResult.success(keep([s.f3_evidence(f"arrived {dist:.2f} from {target.x:.1f},{target.z:.1f}")]), data={"position": (pos.x, pos.y, pos.z)})
        if dist > cfg.walk_segment_blocks:
            k = cfg.walk_segment_blocks / dist
            goal = Vec3(pos.x + (target.x - pos.x) * k, target.y, pos.z + (target.z - pos.z) * k)
            seg_tol = 1.0
        else:
            goal, seg_tol = target, tol
        r = await run.m.move.walk_to(goal, seg_tol)
        run.keep(r)
        last = r
        if r.ok:
            continue
        if r.reason in DEADLY:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason == "motor.blocked" and climb_item is not None and target.y > pos.y + 1.0:
            if await climb_toward(run, target, climb_item):
                continue
        if detours >= cfg.max_detours:
            break
        detours += 1
        s, pos = await _pos(run)
        heading = yaw_to(pos, target) if pos.horizontal_distance(target) > 1e-6 else 0.0
        side = 90.0 if detours % 2 else -90.0
        y = math.radians(wrap_degrees(heading + side))
        d = cfg.detour_blocks * (1 + (detours - 1) // 2)
        aside = Vec3(pos.x - math.sin(y) * d, pos.y, pos.z + math.cos(y) * d)
        run.keep(await run.m.move.walk_to(aside, 1.0))
    raise SkillFailure("survival.travel_failed", f"could not reach {target.x:.1f},{target.z:.1f}" + (f" ({last.reason})" if last else ""), partial=bool(run.evidence))


async def portal_transit(run: SurvivalRun, portal: Vec3, expect: Dimension, *, max_ticks: int) -> Snapshot:
    """Walk into the portal at ``portal`` and wait until F3 shows ``expect``; then step out of it."""
    s, pos = await _pos(run)
    if s.dimension is expect:
        return s
    await step_unsneaked_if_safe(run, portal, 0.3)  # up onto the frame: unsneaked only away from lava
    waited = 0
    chunk = 5
    while waited <= max_ticks:
        s = await run.snap(F3)
        if s.dimension is expect:
            ev = s.f3_evidence(f"dimension now {expect.value}")
            run.add_evidence([ev])
            await _leave_portal(run)
            return await run.snap(F3)
        if s.position is not None and s.position.horizontal_distance(portal) > 0.8:
            await step_unsneaked_if_safe(run, portal, 0.3)
        await run.mc.wait(chunk)
        waited += chunk
    raise SkillFailure("survival.portal_failed", f"still in {s.dimension.value if s.dimension else 'an unknown dimension'} after {waited} ticks", partial=bool(run.evidence))


async def _leave_portal(run: SurvivalRun) -> None:
    """Step out of the portal block on arrival (sideways along the facing), so it does not send us back."""
    s, pos = await _pos(run)
    f = s.facing
    yaw = f.yaw if f is not None else 0.0
    for off in (0.0, 180.0, 90.0, -90.0):
        y = math.radians(wrap_degrees(yaw + off))
        out = Vec3(pos.x - math.sin(y) * 1.6, pos.y, pos.z + math.cos(y) * 1.6)
        r = await run.m.move.walk_to(out, 0.5)
        if r.ok:
            return


# --- items on the ground -----------------------------------------------------------------------------------------------


def item_detections(snap: Snapshot) -> list[Detection]:
    return [d for d in (snap.detections or ()) if d.cls.startswith(ITEM_PREFIX)]


def detection_item(d: Detection) -> str | None:
    """``item.minecraft.ender_pearl`` -> ``minecraft:ender_pearl`` (None for other classes)."""
    if not d.cls.startswith(ITEM_PREFIX):
        return None
    rest = d.cls[len(ITEM_PREFIX):]
    return rest.replace(".", ":", 1) if "." in rest else f"minecraft:{rest}"


async def look_around_for_items(run: SurvivalRun, center: Vec3, radius: float, *, wanted: frozenset[str] | None = None) -> list[tuple[Vec3, Detection]]:
    """Sweep yaw and pitch; estimated positions of item detections within ``radius`` of ``center``.

    With ``wanted``, only those items are returned. Nearest first.
    """
    cfg = run.cfg
    s, pos = await _pos(run)
    found: list[tuple[Vec3, Detection]] = []
    base = s.facing.yaw if s.facing else 0.0
    steps = max(1, int(round(360.0 / cfg.collect_sweep_step_deg)))
    for pitch in cfg.collect_sweep_pitches:
        for k in range(steps):
            yaw = wrap_degrees(base + k * cfg.collect_sweep_step_deg)
            await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=4.0, stepping=False)
            s = await run.snap(F3)
            for d in item_detections(s):
                if wanted is not None and detection_item(d) not in wanted:
                    continue
                p = estimate_position(run.mc, s, d)
                if p is None or p.horizontal_distance(center) > radius:
                    continue
                if all(q.distance(p) > 0.8 for q, _ in found):
                    found.append((p, d))
    found.sort(key=lambda t: t[0].horizontal_distance(pos))
    return found


async def _grid_walk(run: SurvivalRun, center: Vec3) -> int:
    """Walk over a grid of points around ``center`` (``collect_grid_radius_blocks``, stepping
    ``collect_grid_step_blocks``); lava, voids and drops past the voluntary-drop limit stop a leg."""
    cfg = run.cfg
    r, step = cfg.collect_grid_radius_blocks, cfg.collect_grid_step_blocks
    n = int(r // step)
    pts = [Vec3(math.floor(center.x) + 0.5 + i * step, center.y, math.floor(center.z) + 0.5 + j * step) for i in range(-n, n + 1) for j in range(-n, n + 1)]
    s, pos = await _pos(run)
    visited = 0
    while pts:
        p = min(pts, key=lambda q: q.horizontal_distance(pos))
        pts.remove(p)
        r_ = await run.m.move.walk_to(p, 0.3)  # sneaks near deep edges, stops before drops past the limit
        run.keep(r_)
        if r_.reason in DEADLY:
            raise SkillFailure.from_motor(r_, partial=bool(run.evidence))
        await run.mc.wait(4)
        s, pos = await _pos(run)
        visited += 1
    return visited


def _cell_key(p: Vec3) -> tuple[int, int, int]:
    b = p.block()
    return (b.x, b.y, b.z)


async def collect_items(
    run: SurvivalRun,
    center: Vec3,
    *,
    radius: float | None = None,
    rounds: int | None = None,
    climb_item: str | None = None,
    wanted: frozenset[str] | None = None,
) -> int:
    """Walk over the dropped items seen near ``center`` (only ``wanted`` ones when given).

    A spot visited twice without the item disappearing is skipped. Returns the visits made.
    """
    cfg = run.cfg
    rad = radius if radius is not None else cfg.collect_radius_blocks
    visits = 0
    s, pos = await _pos(run)
    if pos.horizontal_distance(center) > 0.8:
        try:
            await travel_to(run, center, tol=0.6, climb_item=climb_item)
        except SkillFailure as f:
            if f.reason != "survival.travel_failed":
                raise
    await run.mc.wait(10)
    tries: dict[tuple[int, int, int], int] = {}
    swept = False
    for _ in range(rounds if rounds is not None else cfg.collect_rounds):
        seen = await look_around_for_items(run, center, rad, wanted=wanted)
        targets = [t for t in seen if tries.get(_cell_key(t[0]), 0) < 2]
        if not targets:
            if swept or cfg.collect_grid_step_blocks <= 0:
                break
            # nothing in view: items can lie in pits the camera does not see into; walk a small
            # grid over the spot (pickup reaches about a block around the player), then look again
            visits += await _grid_walk(run, center)
            swept = True
            continue
        p, _ = targets[0]
        tries[_cell_key(p)] = tries.get(_cell_key(p), 0) + 1
        s, pos = await _pos(run)
        if p.y < pos.y - 0.5:
            # lying below the feet (a pit): stand centred over its cell so the player drops in
            cell = p.block()
            goal, tol = Vec3(cell.x + 0.5, p.y, cell.z + 0.5), 0.15
        else:
            goal, tol = p, 0.35
        # dropping into a one-block pit needs the sneak edge guard off for the last step: only
        # after a fresh hazard read shows no lava and no deep drop within the edge margin; drops
        # deeper than the voluntary-drop limit are refused by the primitive (never allow_drop)
        if tol < 0.3:
            r = await step_unsneaked_if_safe(run, goal, tol)
        else:
            r = run.keep(await run.m.move.walk_to(goal, tol))
        await run.mc.wait(10)
        visits += 1
    return visits


# --- death screen ------------------------------------------------------------------------------------------------------


async def respawn_if_dead(run: SurvivalRun) -> bool:
    """Click 'Respawn' on the death screen and wait for the game view. Returns True if it respawned."""
    s = await run.snap()
    dead = s.dead is True or s.screen_type is ScreenType.DEATH
    if not dead:
        return False
    await run.mc.ensure_running()
    r = await run.ctx.body.click_widget("death.respawn")
    if not r.ok:
        raise SkillFailure("survival.respawn_failed", f"respawn click refused ({r.reason})")
    for _ in range(run.cfg.respawn_wait_ticks // 2):
        s = await run.snap()
        if s.dead is False or s.screen_type is ScreenType.IN_GAME:
            if s.position is not None:
                run.add_evidence([s.evidence(ObsChannel.SCREEN, EvidenceKind.SCREEN, "respawned: game view back") or s.f3_evidence("respawned")])
                return True
        await run.ctx.body.wait_ticks(2)
    raise SkillFailure("survival.respawn_failed", "the death screen stayed up")


__all__ = [
    "Check",
    "climb_toward",
    "collect_items",
    "detection_item",
    "hostiles_in_box",
    "hotbar_count",
    "is_threat",
    "item_detections",
    "known_counts",
    "look_around_for_items",
    "parse_item_key",
    "portal_transit",
    "read_inventory",
    "respawn_if_dead",
    "step_unsneaked_if_safe",
    "threats_within",
    "travel_to",
    "unsneaked_ok",
]
