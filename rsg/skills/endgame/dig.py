"""``endgame.dig_to_stronghold``: dig down into the stronghold at chunk-relative (3, 3).

Preconditions checked in the skill (fail closed, never call parameters: no decision layer
can switch them off):

* a sinking eye recorded within the sink distance of the dig chunk's eye target ("a final
  throw must sink before any digging"), for the estimate and for an explicit ``x``/``z`` alike;
* the water bucket on the hotbar (it is brought there from the inventory);
* the chunk was not already dug to bedrock without stone bricks (``endgame.dig_excluded``).

The descent is a staircase, never a shaft under the feet: the motor's one-step
``staircase_down`` alternately toward east and west, so the dig stays in two adjacent columns
(the cell at (3, 3) and its neighbour) while every step clears the FRONT column and steps
diagonally down into it (``gate.dig.never_straight_down``, ``never_underfoot_or_overhead``).

* An air opening below the next step (``motor.opening_found``) stops the dig. The drop is
  measured by looking down the opening (the F3 targeted block); stone bricks there, or in
  view, mean the stronghold. The player drops in only when the planning fall damage (fact
  formula, rounded up) is within ``entry_drop_max_damage_hp`` (config) and leaves at least the retreat
  health, or when the water bucket can be emptied on the landing block (in reach); otherwise
  ``endgame.drop_unsafe``. A cave (no stone bricks) is entered the same way and the dig goes
  on from its floor.
* Bedrock (``motor.unbreakable``) without stone bricks ends with
  ``endgame.bedrock_no_bricks`` (fallback ``endgame.remeasure_stronghold``); the chunk is
  recorded as excluded (run memory and a ``WAYPOINT`` entry), so the re-measured estimate
  moves to another chunk.
* Exposed lava ends with the motor's reason (``endgame.dig_blocked`` when nothing else applies).

Evidence: the F3 position at each step and the stone-brick reading; the entrance is proposed as
``STRONGHOLD_ENTRANCE``; ``endgame.dig_progress`` events feed the supervisor's ``endgame.dig``.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict

from rsg.core.body import KeyState
from rsg.core.ledger import CoordKind
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.sense import Snapshot

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import BUCKET, PICKAXES, WATER_BUCKET, exclude_chunk, excluded_chunks, position, propose, require_dimension
from .events import DigProgress
from .geometry import dig_spot
from .memory import memory_for
from .signals import latest_entry
from .travel import travel_overland

NAME_DIG = "endgame.dig_to_stronghold"


class DigParams(BaseModel):
    """``x``/``z``: an explicit dig spot (its chunk still needs a sinking eye)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    x: float | None = None
    z: float | None = None


def is_brick(run: EndgameRun, block_id: str | None) -> bool:
    return block_id is not None and block_id in run.ecfg.stone_brick_ids


def bricks_in_view(run: EndgameRun, snap: Snapshot) -> bool:
    return any(d.cls.replace("block.minecraft.", "minecraft:") in run.ecfg.stone_brick_ids for d in snap.detections_of("block.minecraft."))


def _sinking_near(run: EndgameRun, target: tuple[float, float]) -> bool:
    """A throw of this run sank within the sink distance of ``target`` (memory or book)."""
    sink = run.efacts.sink_distance
    for t in memory_for(run).throws.values():
        if t.behaviour == "sinking" and math.hypot(t.x - target[0], t.z - target[1]) <= sink + 1.0:
            return True
    for e in run.view.coords.query(CoordKind.EYE_THROW, Dimension.OVERWORLD, include_proposed=True):
        if str(e.attrs.get("behaviour")) == "sinking" and math.hypot(e.pos.x - target[0], e.pos.z - target[1]) <= sink + 1.0:
            return True
    return False


def dig_target(run: EndgameRun, p: DigParams) -> tuple[tuple[float, float], tuple[int, int]]:
    """The dig cell centre and its chunk: explicit params, else the latest estimate's
    ``dig_at``. Always needs a sinking eye at the chunk's eye target, and a chunk not already
    dug to bedrock without bricks."""
    off = run.efacts.eye_target_offset
    if p.x is not None and p.z is not None:
        chunk = (math.floor(p.x) >> 4, math.floor(p.z) >> 4)
        spot = (math.floor(p.x) + 0.5, math.floor(p.z) + 0.5)
        target: tuple[float, float] = (chunk[0] * 16 + off[0], chunk[1] * 16 + off[1])
    else:
        est = latest_entry(run.view, CoordKind.STRONGHOLD_ESTIMATE, Dimension.OVERWORLD)
        if est is None or not isinstance(est.attrs.get("chunk"), (list, tuple)):
            raise SkillFailure("endgame.no_estimate", "no stronghold estimate recorded")
        chunk = (int(est.attrs["chunk"][0]), int(est.attrs["chunk"][1]))
        t = est.attrs.get("target") or (est.pos.x, est.pos.z)
        target = (float(t[0]), float(t[1]))
        spot = dig_spot(chunk, run.efacts.dig_offset)
    if chunk in excluded_chunks(run):
        raise SkillFailure("endgame.dig_excluded", f"chunk {chunk} was already dug to bedrock without stone bricks: re-measure")
    if not _sinking_near(run, target):
        raise SkillFailure("endgame.no_sinking_eye", f"no eye has sunk at chunk {chunk}: confirm before digging")
    return spot, chunk


async def _water_on_hotbar(run: EndgameRun) -> bool:
    s = await run.snap(HUD)
    if s.hotbar_index_of(WATER_BUCKET, any_variant=True) is not None:
        return True
    r = await run.m.items.select(WATER_BUCKET)
    run.keep(r)
    return r.ok


async def _measure_drop(run: EndgameRun, column: BlockPos) -> tuple[BlockPos | None, str | None, Snapshot]:
    """Measure the opening in front (``column`` = the cleared front cell at feet level): sneak to
    the edge (the sneak guard holds the player there), then look straight down; the first block
    the crosshair meets inside the column is the landing block. A steep look from the middle
    of the own cell would only meet the own floor."""
    s, pos = await position(run)
    yaw0 = math.degrees(math.atan2(-(column.x + 0.5 - pos.x), column.z + 0.5 - pos.z))
    await run.m.aim.look_to(Facing(yaw0, 60.0), tol_deg=2.0, stepping=False)
    await run.mc.move(KeyState(forward=True, sneak=True), 8)  # the sneak guard stops at the edge
    tb, tid = None, None
    for pitch in (90.0, 80.0, 70.0):
        s, pos = await position(run)
        yaw = math.degrees(math.atan2(-(column.x + 0.5 - pos.x), column.z + 0.5 - pos.z))
        await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=1.0, stepping=False)
        s = await run.snap(F3, ObsChannel.DETECTIONS)
        tb, tid = s.targeted_block, s.targeted_block_id
        if tb is not None and tb.x == column.x and tb.z == column.z and tb.y < column.y:
            return tb, tid, s
    # from farther back the crosshair reaches the column's floor only at shallow depths: try
    # points down the far half of the column, nearest first
    s, pos = await position(run)
    fx = 0.3 if column.x + 0.5 > pos.x + 0.2 else (-0.3 if column.x + 0.5 < pos.x - 0.2 else 0.0)
    fz = 0.3 if column.z + 0.5 > pos.z + 0.2 else (-0.3 if column.z + 0.5 < pos.z - 0.2 else 0.0)
    for dy in range(2, 16):
        await run.m.aim.look_at_point(Vec3(column.x + 0.5 + fx, column.y - dy + 0.9, column.z + 0.5 + fz))
        s = await run.snap(F3, ObsChannel.DETECTIONS)
        tb, tid = s.targeted_block, s.targeted_block_id
        if tb is not None and tb.x == column.x and tb.z == column.z and tb.y < column.y - 1:
            return tb, tid, s
    return None, tid, s


async def _enter_opening(run: EndgameRun, here: BlockPos, front: BlockPos, p: DigParams) -> tuple[bool, Snapshot]:
    """Drop into the opening in front; returns (stone bricks seen, snapshot after landing)."""
    floor, floor_id, s = await _measure_drop(run, front)
    bricks = is_brick(run, floor_id) or bricks_in_view(run, s)
    s0, pos = await position(run)
    if floor is None:
        raise SkillFailure("endgame.drop_unsafe", "no floor seen below the opening (deeper than the targeted-block range)", partial=bool(run.evidence))
    drop = pos.y - (floor.y + 1)
    health = s0.health
    dmg = run.efacts.fall_damage(drop)
    eye = run.mc.eye(pos)
    reach = run.efacts.block_reach
    water_ok = math.dist((eye.x, eye.y, eye.z), (floor.x + 0.5, floor.y + 1.0, floor.z + 0.5)) <= reach - 0.2
    run.note(f"opening: drop {drop:.1f} blocks onto {floor_id} (planning damage {dmg:g})")
    used_water = False
    if dmg > 0 and not (dmg <= run.ecfg.entry_drop_max_damage_hp and health is not None and health - dmg >= run.risk.retreat_health_hp):
        if not water_ok or drop > run.ecfg.max_opening_drop_blocks:
            raise SkillFailure("endgame.drop_unsafe", f"a {drop:.0f}-block drop ({dmg:g} hp) with the landing block out of the bucket's reach", partial=bool(run.evidence))
        sel = run.keep(await run.m.items.select(WATER_BUCKET))
        if not sel.ok:
            raise SkillFailure("endgame.drop_unsafe", "no water bucket for a deep drop", partial=bool(run.evidence))
        await run.m.aim.look_at_point(Vec3(floor.x + 0.5, floor.y + 1.0, floor.z + 0.5))
        r = run.keep(await run.m.items.use(1, expect_count_delta=-1))
        if not r.ok:
            raise SkillFailure("endgame.drop_unsafe", f"the water did not go down ({r.reason})", partial=bool(run.evidence))
        used_water = True
        await run.mc.wait(5)
    r = run.keep(await run.m.move.walk_to(Vec3(front.x + 0.5, pos.y, front.z + 0.5), 0.25, sneak=False, allow_drop=True))
    s = await run.mc.settle(30)
    if s.dead:
        raise SkillFailure("core.death", "died entering the opening")
    if used_water:
        sel = run.keep(await run.m.items.select(BUCKET))
        if sel.ok:
            s2, p2 = await position(run)
            await run.m.aim.look_to(Facing(s2.facing.yaw if s2.facing else 0.0, 90.0), tol_deg=2.0, stepping=False)
            run.keep(await run.m.items.use(1, expect_count_delta=-1))
    s, pos = await position(run, ObsChannel.DETECTIONS)
    if not bricks:
        bricks = bricks_in_view(run, s)
    if not bricks:
        # look around at body height: walls of a stronghold room are stone bricks
        for yaw in (0.0, 90.0, 180.0, -90.0):
            await run.m.aim.look_to(Facing(yaw, 10.0), tol_deg=3.0, stepping=False)
            s = await run.snap(F3, ObsChannel.DETECTIONS)
            if is_brick(run, s.targeted_block_id) or bricks_in_view(run, s):
                bricks = True
                break
    return bricks, s


async def _dig(run: EndgameRun, p: DigParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    (tx, tz), chunk = dig_target(run, p)
    if not await _water_on_hotbar(run):
        raise SkillFailure("endgame.missing_items", "the dig needs the water bucket on the hotbar")
    tool = None
    s = await run.snap(HUD)
    for pk in PICKAXES:
        if s.hotbar_index_of(pk, any_variant=True) is not None:
            tool = pk
            break
    await travel_overland(run, Vec3(tx, 0.0, tz), tol=0.6)
    s, pos = await position(run)
    run.keep(await run.m.move.center(feet_block(pos)))
    headings = (Heading.EAST, Heading.WEST)
    k = 0
    bricks_seen = False
    steps = 0
    run.emit(DigProgress, bedrock_reached=False, stone_bricks_seen=False, feet_y=feet_block(pos).y, result="digging")
    while steps < cfg.dig_max_steps:
        s, pos = await position(run)
        here = feet_block(pos)
        h = headings[k % 2]
        r = await run.m.move.staircase_down(here.y - 1, h, tool=tool, max_steps=1)
        run.keep(r)
        for bid in (r.data.get("block_id"),):
            if is_brick(run, bid):
                bricks_seen = True
        if r.ok:
            steps += 1
            k += 1
            if steps % 8 == 0:
                run.emit(DigProgress, bedrock_reached=False, stone_bricks_seen=bricks_seen, feet_y=here.y - 1, result="digging")
            continue
        if r.reason == "motor.opening_found":
            front = h.step(here)
            bricks, s2 = await _enter_opening(run, here, front, p)
            bricks_seen = bricks_seen or bricks
            s2, pos2 = await position(run)
            if bricks:
                run.add_evidence([s2.f3_evidence(f"in the stronghold at {pos2.x:.1f},{pos2.y:.1f},{pos2.z:.1f} (stone bricks)")])
                propose(run, s2, CoordKind.STRONGHOLD_ENTRANCE, pos2, {"method": "dig", "dig_at": [tx, tz], "steps": steps})
                run.emit(DigProgress, bedrock_reached=False, stone_bricks_seen=True, feet_y=feet_block(pos2).y, result="stronghold")
                run.data.update({"entered_at": (pos2.x, pos2.y, pos2.z), "steps": steps})
                return run.succeeded(f"entered the stronghold at y {pos2.y:.0f} after {steps} steps")
            run.emit(DigProgress, bedrock_reached=False, stone_bricks_seen=bricks_seen, feet_y=feet_block(pos2).y, result="opening")
            run.note("opening was a cave; digging on")
            k = 0
            continue
        if r.reason == "motor.unbreakable" and (r.data.get("block_id") == cfg.bedrock_id or "bedrock" in str(r.detail)):
            run.emit(DigProgress, bedrock_reached=True, stone_bricks_seen=bricks_seen, feet_y=here.y, result="bedrock")
            if not bricks_seen:
                exclude_chunk(run, s, chunk)
                raise SkillFailure("endgame.bedrock_no_bricks", f"bedrock at y {here.y - 2} without stone bricks: chunk {chunk} excluded", partial=bool(run.evidence))
            raise SkillFailure("endgame.dig_blocked", "bedrock reached after stone bricks were seen (the room is beside the shaft)", partial=bool(run.evidence))
        if r.reason in ("motor.lava_exposed", "motor.lava_ahead", "motor.hazards_unreadable", "motor.no_support"):
            # try the other column once before giving up
            k += 1
            r2 = run.keep(await run.m.move.staircase_down(here.y - 1, headings[k % 2], tool=tool, max_steps=1))
            if r2.ok:
                steps += 1
                k += 1
                continue
            run.emit(DigProgress, bedrock_reached=False, stone_bricks_seen=bricks_seen, feet_y=here.y, result="blocked")
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        run.emit(DigProgress, bedrock_reached=False, stone_bricks_seen=bricks_seen, feet_y=here.y, result="blocked")
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    raise SkillFailure("endgame.dig_blocked", f"{steps} steps without reaching the stronghold", partial=bool(run.evidence))


DIG_TO_STRONGHOLD = EndgameSkill(
    endgame_spec(
        NAME_DIG,
        "Dig down at chunk-relative (3, 3) by a two-column staircase, water bucket on the hotbar, into the stronghold",
        DigParams,
        6000,
        24000,
        tags=("lava_adjacent", "unsneaked_move_near_edge"),
        phases=("exit_locate", "stronghold"),
        milestones=("stronghold.entered",),
        dimension=Dimension.OVERWORLD,
    ),
    _dig,
)

__all__ = ["DIG_TO_STRONGHOLD", "DigParams", "bricks_in_view", "dig_target", "is_brick"]
