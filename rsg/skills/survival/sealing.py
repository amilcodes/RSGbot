"""Shelter skills: ``survival.seal_in``, ``survival.reinforce_shelter`` (INV-F),
``survival.seal_and_eat`` and ``survival.sleep_or_seal_in`` (the dusk fallback).

All of them build the same verified box (3x3 interior, 2 high, roofed; see
:mod:`rsg.skills.survival.shelter`), which satisfies INV-F's "two blocks thick or a 3x3
interior" by its interior. None of them is a 1x1 or 1x2 seal-in, so none carries the
``shelter_1x1`` tag that ``gate.shelter.geometry`` removes.

* ``seal_in``: close the box where the player stands.
* ``reinforce_shelter``: the player sits in a shelter that fails INV-F (for example a 1x2 cell):
  widen it into the box (its walls are mined into the interior and the ring rebuilt).
* ``seal_and_eat``: seal (unless already verified sealed), eat to a full hunger bar, wait for
  health if asked, then open a doorway (the fortress fallback "health under 10: seal the cell
  and eat").
* ``sleep_or_seal_in``: in the Overworld, sleep without moving the base respawn point: in the
  confirmed respawn bed when it is within the base radius; with no respawn point yet, in a
  placed bed (the "Respawn point set" message makes it the respawn point, so it stays);
  away from the base, or with a monster in the refusal box or detections unknown: seal in.
  The F3 day counter is the sleep evidence.

All of them carry the ``shelter`` gate tag (a roofed box breaks line of sight to the dragon).
"""

from __future__ import annotations

import math
from typing import Awaitable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordEntry
from rsg.core.observation import ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Vec3, seconds_to_ticks
from rsg.motor.context import F3, HUD
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .beds import BedResult, bed_site_at, click_and_sleep, held_bed, pick_up_bed, use_bed
from .builder import Builder, center
from .common import hostiles_in_box, travel_to
from .eat import eat_to
from .geometry import ShelterPlan
from .shelter import ShelterResult, build_box_shelter, open_shelter
from .signals import EXTRA_ENCLOSURE, active_respawn

NAME_SEAL_IN = "survival.seal_in"
NAME_REINFORCE = "survival.reinforce_shelter"
NAME_SEAL_AND_EAT = "survival.seal_and_eat"
NAME_SLEEP_OR_SEAL = "survival.sleep_or_seal_in"
DETECTIONS = ObsChannel.DETECTIONS
FATAL_REASONS = frozenset({"core.death", "motor.took_damage", "motor.fell", "motor.f3_unreadable", "survival.perception_unknown"})
"""Failures of the bed attempt that end the skill instead of falling back to sealing in."""


class SealParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    block: str | None = None


def _builder(run: SurvivalRun, p: SealParams) -> Builder:
    mats = (p.block, *[m for m in run.cfg.building_blocks if m != p.block]) if p.block else None
    return Builder(run, materials=mats)


def _report(run: SurvivalRun, res: ShelterResult) -> None:
    run.data["enclosure_key"] = EXTRA_ENCLOSURE
    run.data["interior_width_blocks"] = res.plan.width
    run.data["wall_thickness_blocks"] = res.wall_thickness


async def _seal_in(run: SurvivalRun, p: SealParams) -> Outcome:
    res = await build_box_shelter(run, builder=_builder(run, p))
    _report(run, res)
    return run.succeeded(f"sealed in: {res.placed} placed, {res.broken} broken, 3x3 interior")


async def _reinforce(run: SurvivalRun, p: SealParams) -> Outcome:
    res = await build_box_shelter(run, builder=_builder(run, p))
    _report(run, res)
    return run.succeeded(f"shelter widened to a {res.plan.width}x{res.plan.width} interior ({res.broken} mined, {res.placed} placed)")


def already_sealed(run: SurvivalRun) -> bool:
    """The view's ``survival.enclosure`` reading says the player is walled in and roofed (confidently)."""
    r = run.view.extra(EXTRA_ENCLOSURE)
    if r is None:
        return False
    v = r.value_or_none(run.risk.min_perception_confidence)
    return isinstance(v, dict) and v.get("walled_in") is True and v.get("roofed") is True


class SealAndEatParams(SealParams):
    target_hunger: int | None = Field(None, ge=1, le=20)
    heal_to_hp: float | None = Field(None, gt=0.0, le=20.0)
    max_heal_s: float = Field(30.0, ge=0.0, le=300.0)
    unseal: bool = True


async def _seal_and_eat(run: SurvivalRun, p: SealAndEatParams) -> Outcome:
    b = _builder(run, p)
    res: ShelterResult | None = None
    if not already_sealed(run):
        res = await build_box_shelter(run, builder=b)
        _report(run, res)
    goal = min(p.target_hunger or run.facts.max_hunger, run.facts.max_hunger)
    s = await run.snap(HUD)
    if s.hunger is None:
        raise SkillFailure("survival.perception_unknown", "hunger unknown (HUD)", partial=bool(run.evidence))
    if s.hunger < goal:
        start, end, eaten = await eat_to(run, goal)
        run.data.update({"hunger_before": start, "hunger_after": end, "eaten": eaten})
    else:
        run.add_evidence([s.hud_evidence(f"hunger {s.hunger} already full", after=s.hunger)])
    healed: float | None = None
    if p.heal_to_hp is not None:
        waited, limit = 0, seconds_to_ticks(p.max_heal_s)
        while True:
            s = await run.snap(HUD)
            if s.health is not None and s.health >= p.heal_to_hp:
                healed = s.health
                run.add_evidence([s.hud_evidence(f"health {s.health:g} >= {p.heal_to_hp:g}", after=s.health)])
                break
            if waited >= limit:
                break
            await run.mc.wait(20)
            waited += 20
        if healed is None:
            # still hurt: stay sealed (no doorway) and say so; the caller decides what next
            run.data["health_after"] = s.health
            raise SkillFailure("core.partial_progress", f"sealed and ate, but health {s.health} did not reach {p.heal_to_hp:g} in {p.max_heal_s:g} s (left sealed)", partial=True)
    if p.unseal and res is not None:
        await open_shelter(run, res.plan, builder=b)
    return run.succeeded("sealed, ate" + (f", healed to {healed:g}" if healed is not None else "") + (" and reopened" if p.unseal and res is not None else ""))


class SleepOrSealParams(SealParams):
    max_wait_s: float = Field(30.0, ge=0.0, le=120.0)


BED_HEAD_REACH = 2.0
"""The refusal box is centred on the clicked bed's head, at most this many blocks from the
player's cell when the bed goes in front of the player (foot 1, head 2): the box checked
before placing is widened by it (a superset of the game's box)."""


def _ow_spawn(run: SurvivalRun) -> CoordEntry | None:
    """The message-confirmed respawn bed, when it is in the Overworld (None otherwise)."""
    e = active_respawn(run.view)
    return e if e is not None and e.dimension is Dimension.OVERWORLD else None


async def _sleep_or_seal(run: SurvivalRun, p: SleepOrSealParams) -> Outcome:
    """Dusk: sleep without moving the base respawn point, else seal in.

    * A confirmed respawn bed within ``base_max_blocks``: sleep in THAT bed (no new bed, no
      message, the spawn stays).
    * A confirmed respawn bed farther away: no bed here. 1.16.1 sets the spawn on the click
      even when sleep is refused, which would move the respawn point off the base (INV-D) and
      orphan the bank chests linked to it (INV-A): seal in instead.
    * No confirmed respawn point: place the held bed and sleep. A bed the "Respawn point set"
      message confirmed is the respawn point and stays (taken back only with
      ``pick_up_bed_after_sleep``, which then reports the respawn point invalidated).
    """
    s = await run.snap(F3)
    if s.dimension is None or s.position is None:
        raise SkillFailure("survival.perception_unknown", "position or dimension unknown (F3)")
    b = _builder(run, p)
    keep_clear: tuple[BlockPos, ...] = ()
    if s.dimension is not Dimension.OVERWORLD:
        why = "not in the Overworld"
    elif (spawn := _ow_spawn(run)) is not None:
        d = spawn.pos.horizontal_distance(s.position)
        if d > run.cfg.base_max_blocks:
            why = f"{d:.0f} blocks from the respawn bed: a bed here would move the respawn point off the base"
        else:
            done, why, keep_clear = await _sleep_in_base_bed(run, p, b, spawn)
            if done is not None:
                return done
    elif await held_bed(run) is None:
        why = "no bed held"
    else:
        done, why, keep_clear = await _place_and_sleep(run, p, b)
        if done is not None:
            return done
    run.note(f"sealing in: {why}")
    res2 = await _seal_beside(run, b, keep_clear)
    _report(run, res2)
    run.data["sleep_skipped"] = why
    return run.succeeded(f"sealed in ({why})" + _spawn_suffix(run))


def _spawn_suffix(run: SurvivalRun) -> str:
    if run.data.get("respawn_invalidated"):
        return "; the bed was taken back, so the respawn point it set is gone (INV-D not met)"
    if run.data.get("bed_left_placed"):
        return "; the bed stays as the respawn point"
    return ""


def _refusal_box_hostiles(run: SurvivalRun, s: Snapshot, center_pos: Vec3, extra: float) -> str | None:
    """Why the bed must not be tried here (a monster in the refusal box, or detections unknown), else None."""
    hb, vb = run.facts.refusal_box
    near = hostiles_in_box(s, center_pos, hb + extra, vb, run.mc)
    if near is None:
        return "detections unknown: the refusal box cannot be checked"
    if near:
        return f"{near[0].cls} in the refusal box"
    return None


async def _sleep_in_base_bed(run: SurvivalRun, p: SleepOrSealParams, b: Builder, spawn: CoordEntry) -> tuple[Outcome | None, str, tuple[BlockPos, ...]]:
    """Walk to the respawn bed (within the base radius) and sleep in it: the spawn does not move."""
    s = await run.snap(F3, DETECTIONS)
    why = _refusal_box_hostiles(run, s, spawn.pos, 1.0)
    if why is not None:
        return None, why, ()
    if not _time_for_open_air(run):
        return None, "too late to walk to the respawn bed and still seal in if refused", ()
    foot = spawn.pos.block()
    try:
        await travel_to(run, Vec3(foot.x + 0.5, float(foot.y), foot.z + 0.5), tol=run.cfg.bed_approach_blocks)
    except SkillFailure as f:
        if f.reason in FATAL_REASONS:
            raise
        return None, f"respawn bed not reached ({f.reason})", ()
    found = await bed_site_at(run, b, spawn)
    if found is None:
        return None, "no bed seen at the respawn point", ()
    site, item = found
    try:
        res = await click_and_sleep(run, site, item, sleep=True, max_wait_ticks=seconds_to_ticks(p.max_wait_s), propose=False)
    except SkillFailure as f:
        if f.reason in FATAL_REASONS:
            raise
        return None, f.reason, site.cells
    run.data.update({"bed": (site.foot.x, site.foot.y, site.foot.z), "messages": res.messages, "slept": res.slept, "base_bed": True})
    if res.slept:
        return run.succeeded("slept in the respawn bed through the night (respawn point unchanged)"), "", ()
    return None, res.refused or "the night did not end", site.cells


async def _place_and_sleep(run: SurvivalRun, p: SleepOrSealParams, b: Builder) -> tuple[Outcome | None, str, tuple[BlockPos, ...]]:
    """No confirmed respawn point: place the held bed in front and sleep (or seal first when late)."""
    s = await run.snap(F3, DETECTIONS)
    if s.position is None:
        raise SkillFailure("survival.perception_unknown", "position unknown (F3)")
    why = _refusal_box_hostiles(run, s, s.position, BED_HEAD_REACH)
    if why is not None:
        return None, why, ()
    if not _time_for_open_air(run):
        # too close to the first outdoor spawns for a refused bed to leave time to seal in:
        # seal in first, then sleep inside the shelter (a refusal then costs nothing)
        return await _seal_then_sleep(run, p, b), "", ()
    here = s.position.block()
    try:
        res = await use_bed(run, b, sleep=True, max_wait_ticks=seconds_to_ticks(p.max_wait_s))
    except SkillFailure as f:
        if f.reason in FATAL_REASONS:
            raise
        return None, f.reason, ()  # any other trouble with the bed: seal in instead
    run.data.update({"bed": (res.site.foot.x, res.site.foot.y, res.site.foot.z), "messages": res.messages, "slept": res.slept})
    kept = await _settle_bed(run, b, res, stand=here)
    if res.slept:
        return run.succeeded("slept through the night" + (" (respawn point set at this bed)" if kept and res.respawn_set else "") + _spawn_suffix(run)), "", ()
    return None, res.refused or "the night did not end", (res.site.cells if kept else ())


async def _settle_bed(run: SurvivalRun, b: Builder, res: BedResult, *, stand: BlockPos | None) -> bool:
    """Keep or take back a bed this skill placed. Returns True when the bed stays placed.

    A bed the respawn message confirmed is the respawn point: it stays unless
    ``pick_up_bed_after_sleep`` asks for it, and then the respawn point is reported gone. A bed
    no message confirmed is taken back (best effort) to keep the kit."""
    if res.respawn_set and not run.cfg.pick_up_bed_after_sleep:
        run.data["bed_left_placed"] = True
        return True
    broken = False
    try:
        run.data["bed_picked_up"] = await pick_up_bed(run, b, res.site, res.item, stand=stand)
        broken = True
    except SkillFailure as f:
        if f.reason in FATAL_REASONS:
            raise
        run.note(f"bed pick-up failed: {f.reason}")
        run.data["bed_pick_up_failed"] = f.reason
    if broken and res.respawn_set:
        run.data["respawn_invalidated"] = True
    if broken and stand is not None:
        # back to the cell the bed was planned from (its terrain was the one checked), best effort
        r = run.keep(await run.m.move.walk_to(Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5), 0.3))
        if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    if not broken:
        run.data["bed_left_placed"] = res.respawn_set
        return True
    return False


async def _seal_beside(run: SurvivalRun, b: Builder, keep: tuple[BlockPos, ...]) -> ShelterResult:
    """Seal in near where the player stands, never breaking ``keep`` (a bed that is the respawn
    point). First a cell or two away from it (:func:`_step_clear_of`; measured faster than
    building around the bed); if the terrain there defeats the builder (a non-fatal failure),
    back on the original cell with the bed left standing inside the shelter (``keep``), unless
    the bed sits where the player must step down from the roofing pillar."""

    def builder() -> Builder:
        nb = Builder(run, materials=b.materials)
        for c in keep:
            nb.mark(c, True, "bed")  # placed and clicked: solid, never cleared
        return nb

    if not keep:
        return await build_box_shelter(run, builder=Builder(run, materials=b.materials))
    s = await run.snap(F3)
    origin = s.position.block() if s.position is not None else None
    spot = await _step_clear_of(run, keep)
    if spot is None:
        run.note("could not step clear of the bed")
    try:
        return await build_box_shelter(run, builder=builder(), keep=keep)
    except SkillFailure as f:
        if spot is None or origin is None or spot == origin or f.reason in FATAL_REASONS or f.reason in ("survival.lava_in_plan", "motor.lava_exposed", "survival.not_enough_blocks"):
            raise
        plan = ShelterPlan(origin, run.cfg.shelter_interior_half_width, run.cfg.shelter_interior_height)
        if plan.step_down_cell() in keep or origin in keep:
            raise
        run.note(f"shelter at {spot} failed ({f.reason}): building round the bed at {origin}")
    r = run.keep(await run.m.move.walk_to(Vec3(origin.x + 0.5, float(origin.y), origin.z + 0.5), 0.3))
    if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
        raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    return await build_box_shelter(run, builder=builder(), keep=keep)


async def _step_clear_of(run: SurvivalRun, cells: tuple[BlockPos, ...], *, avoid: set[BlockPos] = frozenset()) -> BlockPos | None:  # type: ignore[assignment]
    """Move a cell or two so that ``cells`` (a bed that must not be broken) stay out of the
    shelter built around the player's cell; returns the cell reached (None: no move worked).

    Preferred: clear of the whole footprint (interior and wall ring). Else clear of the
    interior only: a bed cell in the wall ring is safe, because walls are only ever placed,
    never cleared, and the bed counts as wall at floor level (the block above it is placed).
    Short axis-aligned moves keep the terrain the shelter was planned on; ``avoid`` skips
    spots already tried."""
    half = run.cfg.shelter_interior_half_width

    def clear_of(c: BlockPos, need: int) -> bool:
        return all(max(abs(x.x - c.x), abs(x.z - c.z)) >= need or abs(x.y - c.y) > run.cfg.shelter_interior_height for x in cells)

    s = await run.snap(F3)
    if s.position is None:
        return None
    pos = s.position
    here = pos.block()
    if here not in avoid and clear_of(here, half + 2):
        return here
    mx = sum(c.x + 0.5 for c in cells) / len(cells)
    mz = sum(c.z + 0.5 for c in cells) / len(cells)
    dx, dz = pos.x - mx, pos.z - mz
    ax, az = (1 if dx >= 0 else -1, 0) if abs(dx) >= abs(dz) else (0, 1 if dz >= 0 else -1)
    for need in (half + 2, half + 1):
        if here not in avoid and clear_of(here, need):
            return here
        for vx, vz in ((ax, az), (-az, ax), (az, -ax), (-ax, -az)):
            for k in (1, 2, 3):
                cell = here.offset(vx * k, 0, vz * k)
                if cell in avoid or not clear_of(cell, need):
                    continue
                r = run.keep(await run.m.move.walk_to(Vec3(cell.x + 0.5, pos.y, cell.z + 0.5), 0.3))
                if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
                    raise SkillFailure.from_motor(r, partial=bool(run.evidence))
                s2 = await run.snap(F3)
                if s2.position is not None and s2.position.block() not in avoid and clear_of(s2.position.block(), half + 1):
                    await center(run)
                    return s2.position.block()
                break  # this direction is blocked: try the next one
    return None


def _time_for_open_air(run: SurvivalRun) -> bool:
    """Is there time to try the bed in the open and still seal in before the first outdoor
    spawns if the bed is refused? Unknown day time: no (seal first)."""
    dt = run.ctx.clock.day_time_ticks()
    if dt is None:
        return False
    first = run.facts.first_outdoor_spawn
    if dt >= first:
        return False
    return first - max(dt, run.facts.sleep_window_start) >= run.cfg.bed_attempt_ticks_estimate + run.cfg.seal_ticks_estimate


async def _seal_then_sleep(run: SurvivalRun, p: SleepOrSealParams, b: Builder) -> Outcome:
    """Build the shelter (pillar removed: the 3x3 floor holds a bed), sleep inside it, reopen in the morning."""
    res = await build_box_shelter(run, builder=b, remove_pillar=True)
    _report(run, res)
    q = res.plan.step_down_cell()
    await b.goto(q)
    try:
        bed = await use_bed(run, Builder(run, materials=b.materials), sleep=True, max_wait_ticks=seconds_to_ticks(p.max_wait_s))
    except SkillFailure as f:
        if f.reason in FATAL_REASONS:
            raise
        run.data["sleep_skipped"] = f.reason
        return run.succeeded(f"sealed in; no bed inside ({f.reason})")
    run.data.update({"bed": (bed.site.foot.x, bed.site.foot.y, bed.site.foot.z), "messages": bed.messages, "slept": bed.slept, "sealed_first": True})
    kept = await _settle_bed(run, b, bed, stand=q)
    if bed.slept:
        if run.cfg.open_after_sleep:
            await _best_effort(run, "reopening", open_shelter(run, res.plan, builder=Builder(run, materials=b.materials)))
        return run.succeeded("sealed in, then slept through the night inside" + (" (respawn point set at this bed)" if kept and bed.respawn_set else "") + _spawn_suffix(run))
    run.data["sleep_skipped"] = bed.refused or "the night did not end"
    return run.succeeded(f"sealed in ({run.data['sleep_skipped']})" + _spawn_suffix(run))


async def _best_effort(run: SurvivalRun, what: str, step: Awaitable[object]) -> None:
    """Tidy-up after the goal is already verified (sealed, slept): a failure is noted, not fatal."""
    try:
        await step
    except SkillFailure as f:
        if f.reason in FATAL_REASONS:
            raise
        run.note(f"{what} failed: {f.reason}")
        run.data[f"{what.replace(' ', '_').replace('-', '_')}_failed"] = f.reason


SHELTER_TAGS: tuple[str, ...] = ("shelter",)
"""A roofed, walled box breaks line of sight to the dragon: ``gate.dragon.first_perch_in_open``
removes these skills during the first perch (gate tag vocabulary: hide, enter_fountain, shelter)."""

SEAL_IN = SurvivalSkill(
    make_spec(NAME_SEAL_IN, "Seal in: a roofed shelter with a 3x3 interior (INV-F), verified cell by cell", SealParams, 2400, 6000, tags=SHELTER_TAGS, risk=RiskClass.LOW),
    _seal_in,
)
REINFORCE_SHELTER = SurvivalSkill(
    make_spec(NAME_REINFORCE, "Widen the current shelter to a roofed 3x3 interior (INV-F, corner hits)", SealParams, 2400, 6000, tags=SHELTER_TAGS, risk=RiskClass.LOW),
    _reinforce,
)
SEAL_AND_EAT = SurvivalSkill(
    make_spec(NAME_SEAL_AND_EAT, "Seal in (3x3 interior), eat to full, then open a doorway", SealAndEatParams, 3600, 9600, tags=SHELTER_TAGS, risk=RiskClass.LOW),
    _seal_and_eat,
)
SLEEP_OR_SEAL_IN = SurvivalSkill(
    make_spec(NAME_SLEEP_OR_SEAL, "Dusk: sleep in the base respawn bed or (no respawn point yet) a placed bed, else seal in", SleepOrSealParams, 3600, 9600, tags=("uses_bed", *SHELTER_TAGS), risk=RiskClass.LOW),
    _sleep_or_seal,
)
