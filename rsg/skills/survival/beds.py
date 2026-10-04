"""Beds: place, click, sleep, pick up; and ``survival.set_respawn`` (INV-D).

A bed is used only in the Overworld (beds explode elsewhere; ``gate.bed.outside_overworld``
removes every ``uses_bed`` skill there, and the motor primitive refuses it too). The respawn
point counts only after the "Respawn point set" message (lang key ``block.minecraft.set_spawn``)
is read AFTER the click: fact ``bed.daytime_click_sets_spawn`` is untested and its
conservative policy is to require the message. The skill proposes the BED_SPAWN coordinate
before clicking (the world model's convention) and the world model confirms it from the
message (``confirmed_by_message``).

Sleeping is attempted from the conservative start of the sleep window
(``daycycle.sleep_window_start_tick``); the night has ended when the F3 day counter
advances. 1.16.1 refusal messages (monsters nearby, too far, obstructed) end the attempt
with ``survival.bed_refused``. A skill never writes the run's GameClock: a skipped night is
published as ``survival.bed_clicked`` with ``slept`` and the F3 day counters (the runner /
supervisor / world model own the clock; see the requests in docs/modules/skills_survival.md).

1.16.1 sets the spawn (and prints "Respawn point set") BEFORE the night and monster checks,
so a refused click on a new bed still moves the respawn point. A bed the message confirmed
is the respawn point: breaking it sends the next respawn to world spawn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import KeyState
from rsg.core.ledger import CoordEntry, CoordKind
from rsg.core.outcome import Outcome
from rsg.core.predicates import PredicateSpec
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor import MotorAbort
from rsg.motor.context import F3, HUD
from rsg.motor.geometry import BlockFace, Face, Heading
from rsg.motor.primitives.blocks import aim_at_block
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .builder import Builder, center
from .common import travel_to
from .events import BedClicked, BedPickedUp
from .geometry import HORIZONTAL, BedSite, bed_sites
from .messages import BED_KEYS, BED_NO_SLEEP, BED_REFUSALS, RESPAWN_SET, ChatWatch, SeenMessage, message_evidence
from .signals import accepted

NAME_SET_RESPAWN = "survival.set_respawn"
BED_SUFFIX = "_bed"


def _triple(b: BlockPos) -> tuple[int, int, int]:
    return (b.x, b.y, b.z)


@dataclass
class BedResult:
    site: BedSite
    item: str
    messages: list[str] = field(default_factory=list)
    respawn_set: bool = False
    slept: bool = False
    refused: str | None = None
    day_before: int | None = None
    day_after: int | None = None


async def held_bed(run: SurvivalRun) -> str | None:
    """A bed item in the hotbar, else in the verified inventory (None when there is none)."""
    s = await run.snap(HUD)
    for slot in s.hotbar or ():
        if slot.stack is not None and slot.stack.item.endswith(BED_SUFFIX):
            return slot.stack.item
    inv = run.view.inventory
    if inv.known:
        for (item, _), n in inv.counts().items():
            if item.endswith(BED_SUFFIX) and n > 0:
                return item
    return None


async def _wake_cell_ok(b: Builder, site: BedSite, here: BlockPos) -> bool:
    """A free standing cell beside the bed (solid floor, two free cells). The player's own cell
    qualifies when it is beside the bed: the player stands on its floor in its two cells."""
    for c in site.wake_cells:
        if c == here:
            return True
    for c in site.wake_cells:
        if c in b.lava or not b.standable(c):
            continue
        if await b.probe(c) is False and await b.probe(c.offset(0, 1, 0)) is False and await b.probe(c.offset(0, -1, 0)) is True:
            return True
    return False


async def find_bed_site(run: SurvivalRun, b: Builder) -> BedSite:
    """Two free cells in front of the player on solid floor, free headroom above both (1.16.1
    obstruction rule) and a free standing cell beside the bed (plants are cleared)."""
    s, feet, here = await b.feet()
    yaw = s.facing.yaw if s.facing else None
    for site in bed_sites(here, yaw)[: run.cfg.max_bed_sites]:
        ok = True
        for cell in site.cells:
            st = await b.probe(cell)
            if st is None or cell in b.lava:
                ok = False
                break
            if st is True:
                ok = False
                break
        if not ok:
            continue
        floors_ok = True
        for f in site.floors:
            if await b.probe(f) is not True:
                floors_ok = False
                break
        if not floors_ok:
            continue
        blocked = False
        for cell in site.headroom_cells:
            if await b.probe(cell) is not False and cell not in b.nonsolid:
                blocked = True
                break
        if blocked or not await _wake_cell_ok(b, site, here):
            continue
        for cell in site.cells:
            if cell in b.nonsolid:
                await b.clear(cell)
        return site
    raise SkillFailure("survival.bed_site", f"no two free cells on solid floor around {here}", partial=bool(run.evidence))


async def place_bed(run: SurvivalRun, b: Builder, site: BedSite, item: str) -> None:
    """Face the site's heading and place the bed against the floor of its foot cell; F3-verified."""
    s = await run.snap(F3)
    if s.dimension is not Dimension.OVERWORLD:
        raise SkillFailure("survival.wrong_dimension", "beds explode outside the Overworld (gate.bed.outside_overworld)")
    await run.m.aim.look_to(Facing(site.heading.yaw, 45.0), 5.0, stepping=False)
    floor = site.floors[0]
    async with run.mc.holding(KeyState(sneak=True)):
        r = await run.m.blocks.place_on(BlockFace(floor, Face.UP), item, stepping=False)
    run.require(r)
    bid = r.data.get("block_id")
    if not (isinstance(bid, str) and bid.endswith(BED_SUFFIX)):
        raise SkillFailure("motor.place_unverified", f"placed {bid}, not a bed", partial=True)
    b.mark(site.foot, True, bid)
    b.mark(site.head, True, bid)


def propose_bed_spawn(run: SurvivalRun, snap: Snapshot, site: BedSite) -> str | None:
    """Propose the BED_SPAWN entry before clicking (confirmed by the world model from the message)."""
    r = snap.reading(F3)
    if not r.known or snap.dimension is None:
        return None
    pos = Vec3(site.foot.x + 0.5, float(site.foot.y), site.foot.z + 0.5)
    return run.ctx.coords.propose(
        CoordKind.BED_SPAWN,
        snap.dimension,
        pos,
        confidence=r.confidence,
        provenance=r.provenance,
        stamp=r.stamp,
        proposer=run.name,
        attrs={"bed_head": _triple(site.head), "proposed_by": run.name},
    )


async def click_bed(run: SurvivalRun, site: BedSite) -> tuple[list[SeenMessage], Snapshot]:
    """Aim at the bed and use it (not sneaking: sneak + use with an item in hand would place it)."""
    lang = run.ctx.extras.get("lang")
    watch = ChatWatch.for_keys(BED_KEYS, lang if isinstance(lang, dict) else None)
    s = await run.snap(F3)
    watch.mark(s)
    async with run.mc.holding(KeyState()):
        try:
            await aim_at_block(run.mc, site.foot, stepping=False)
        except MotorAbort:
            await aim_at_block(run.mc, site.head, stepping=False)
        await run.mc.ensure_running()
        run.mc.check_cancel()
        await run.mc.body.use(1)
        await run.mc.wait(run.cfg.bed_click_wait_ticks)
    s = await run.snap(F3)
    return watch.new(s), s


async def wait_for_sleep_window(run: SurvivalRun, max_ticks: int) -> int | None:
    """Wait (world running) until the estimated day time reaches the conservative sleep tick."""
    start = run.facts.sleep_window_start
    waited = 0
    while waited < max_ticks:
        dt = run.ctx.clock.day_time_ticks()
        if dt is None or dt >= start:
            return dt
        n = min(20, start - dt, max_ticks - waited)
        await run.mc.wait(max(1, n))
        waited += max(1, n)
    return run.ctx.clock.day_time_ticks()


async def sleep_through(run: SurvivalRun, day_before: int | None) -> int | None:
    """After a click at night: wait the sleep time and check that the F3 day counter advanced.

    Returns the new F3 day (truthy) when it advanced, else None. The run's GameClock is not
    touched here: the caller publishes the observation (``BedClicked.slept`` / ``day_after``)."""
    total = run.facts.sleep_ticks + run.cfg.sleep_extra_wait_ticks
    waited = 0
    s = await run.snap(F3)
    while waited < total:
        await run.mc.wait(10)
        waited += 10
        s = await run.snap(F3)
        day = s.f3.day if s.f3 is not None else None
        if day_before is not None and day is not None and day > day_before:
            run.add_evidence([s.f3_evidence(f"F3 day {day_before} -> {day}: the night was skipped", before=day_before, after=day)])
            return day
    return None


async def pick_up_bed(run: SurvivalRun, b: Builder, site: BedSite, item: str, *, stand: BlockPos | None = None) -> bool:
    """Step off the bed, break it and walk over the drop. True when the hotbar shows the bed again."""
    s = await run.snap(HUD)
    before = s.hotbar_count(item) or 0
    if stand is not None:
        r = await run.m.move.walk_to(Vec3(stand.x + 0.5, float(stand.y), stand.z + 0.5), 0.3)  # the primitive sneaks near edges
        run.keep(r)
    _, feet, here = await b.feet()
    target = site.foot if site.foot not in b.body_at(feet) else site.head
    await b.clear(target)
    r = await run.m.move.walk_to(Vec3(target.x + 0.5, float(target.y), target.z + 0.5), 0.3)
    run.keep(r)
    await run.mc.wait(10)
    s = await run.snap(HUD)
    after = s.hotbar_count(item)
    ok = after is not None and after > before
    if ok:
        run.add_evidence([s.hud_evidence(f"{item}: {before} -> {after} (bed picked up)", before=before, after=after)])
    if s.dimension is not None:
        run.publish(BedPickedUp(skill=run.name, bed=_triple(site.foot), dimension=s.dimension.value))
    return ok


async def use_bed(run: SurvivalRun, b: Builder, *, sleep: bool, max_wait_ticks: int = 600) -> BedResult:
    """Place a bed in front of the player, propose BED_SPAWN, click it (sleeping when ``sleep``)."""
    item = await held_bed(run)
    if item is None:
        raise SkillFailure("survival.no_bed", "no bed in the hotbar or the verified inventory")
    await center(run)
    site = await find_bed_site(run, b)
    await place_bed(run, b, site, item)
    return await click_and_sleep(run, site, item, sleep=sleep, max_wait_ticks=max_wait_ticks, propose=True)


async def click_and_sleep(run: SurvivalRun, site: BedSite, item: str, *, sleep: bool, max_wait_ticks: int = 600, propose: bool = True) -> BedResult:
    """Click a placed bed (sleeping when ``sleep``); ``propose`` the BED_SPAWN entry first (a new
    bed; clicking the bed that already is the respawn point prints no message and proposes nothing)."""
    res = BedResult(site, item)
    if sleep:
        await wait_for_sleep_window(run, max_wait_ticks)
    s = await run.snap(F3)
    day_before = s.f3.day if s.f3 is not None else None
    res.day_before = day_before
    if propose:
        propose_bed_spawn(run, s, site)  # just before the click: the world model pairs it with the message
    for _ in range(3):
        msgs, s = await click_bed(run, site)
        keys = [m.key for m in msgs]
        res.messages.extend(keys)
        for m in msgs:
            if m.key == RESPAWN_SET:
                res.respawn_set = True
                run.add_evidence([message_evidence(s, m, "chat: Respawn point set (block.minecraft.set_spawn)")])
        refusal = next((k for k in keys if k in BED_REFUSALS), None)
        if refusal is not None:
            res.refused = refusal
            break
        if not sleep:
            break
        if BED_NO_SLEEP in keys:
            await wait_for_sleep_window(run, max_wait_ticks)
            continue
        res.day_after = await sleep_through(run, day_before)
        res.slept = res.day_after is not None
        break
    if s.f3 is not None and s.dimension is not None:
        run.publish(
            BedClicked(
                skill=run.name,
                bed=_triple(site.foot),
                message_keys=tuple(res.messages),
                respawn_confirmed=res.respawn_set,
                slept=res.slept,
                day_before=res.day_before,
                day_after=res.day_after,
            )
        )
    return res


async def bed_site_at(run: SurvivalRun, b: Builder, entry: CoordEntry) -> tuple[BedSite, str] | None:
    """The bed of a BED_SPAWN entry as it stands now: the foot cell must show a bed (F3 targeted
    block); the head comes from ``bed_head`` or from a neighbouring bed block. None when absent."""
    foot = entry.pos.block()
    if await b.probe(foot) is not True:
        return None
    fid = b.cells.ids.get(foot)
    if not (isinstance(fid, str) and fid.endswith(BED_SUFFIX)):
        return None
    head = entry.attrs.get("bed_head")
    heads = [BlockPos(*head)] if isinstance(head, (list, tuple)) and len(head) == 3 else [h.step(foot) for h in HORIZONTAL]
    for hc in heads:
        if abs(hc.x - foot.x) + abs(hc.z - foot.z) != 1 or hc.y != foot.y:
            continue
        if await b.probe(hc) is True and str(b.cells.ids.get(hc) or "").endswith(BED_SUFFIX):
            return BedSite(foot, Heading.of_delta(hc.x - foot.x, hc.z - foot.z)), fid
    return None


# --- survival.set_respawn ---------------------------------------------------------------------------------------------


class SetRespawnParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    near: Literal["auto", "here", "ow_portal", "portal_room"] = "auto"
    max_blocks: float | None = Field(None, gt=0.0, le=64.0)


async def go_near_anchor(run: SurvivalRun, near: str, max_blocks: float) -> Vec3 | None:
    """Walk to within ``max_blocks - 2`` of the base anchor (OW portal / portal room); returns the anchor."""
    s = await run.snap(F3)
    pos = s.position
    if pos is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown")
    kinds = {"ow_portal": (CoordKind.OW_PORTAL,), "portal_room": (CoordKind.PORTAL_ROOM,), "auto": (CoordKind.OW_PORTAL, CoordKind.PORTAL_ROOM)}.get(near, ())
    anchors = [e for k in kinds for e in accepted(run.view, k, Dimension.OVERWORLD)]
    if not anchors:
        return None
    a = min(anchors, key=lambda e: e.pos.horizontal_distance(pos))
    if near == "auto" and a.pos.horizontal_distance(pos) > 4 * max_blocks:
        return None  # far from any base: set the respawn point here
    d = a.pos.horizontal_distance(pos)
    if d > max_blocks - 2.0:
        k = (d - (max_blocks - 3.0)) / d
        goal = Vec3(pos.x + (a.pos.x - pos.x) * k, a.pos.y, pos.z + (a.pos.z - pos.z) * k)
        run.require(await travel_to(run, goal, tol=1.0))
    return a.pos


async def _set_respawn(run: SurvivalRun, p: SetRespawnParams) -> Outcome:
    await run.fresh_view()
    s = await run.snap(F3)
    if s.dimension is None:
        raise SkillFailure("survival.perception_unknown", "dimension unknown (F3)")
    if s.dimension is not Dimension.OVERWORLD:
        raise SkillFailure("survival.wrong_dimension", "beds explode outside the Overworld (gate.bed.outside_overworld)")
    max_blocks = p.max_blocks if p.max_blocks is not None else run.cfg.base_max_blocks
    anchor = None if p.near == "here" else await go_near_anchor(run, p.near, max_blocks)
    b = Builder(run)
    res = await use_bed(run, b, sleep=False)
    run.data.update({"bed": _triple(res.site.foot), "messages": res.messages, "anchor": None if anchor is None else (anchor.x, anchor.y, anchor.z)})
    if res.refused is not None:
        raise SkillFailure("survival.bed_refused", res.refused, partial=bool(run.evidence))
    if not res.respawn_set:
        raise SkillFailure("survival.respawn_unconfirmed", f"messages after the click: {res.messages}", partial=bool(run.evidence))
    return run.succeeded(f"respawn point set at the bed {_triple(res.site.foot)}")


SET_RESPAWN = SurvivalSkill(
    make_spec(
        NAME_SET_RESPAWN,
        "Place a bed at the base, click it and read 'Respawn point set' (INV-D)",
        SetRespawnParams,
        600,
        2400,
        tags=("uses_bed",),
        risk=RiskClass.LOW,
        preconditions=(PredicateSpec(name="core.in_dimension", args={"dimension": Dimension.OVERWORLD.value}),),
    ),
    _set_respawn,
)

__all__ = [
    "BedResult",
    "SET_RESPAWN",
    "SetRespawnParams",
    "bed_site_at",
    "click_and_sleep",
    "click_bed",
    "find_bed_site",
    "go_near_anchor",
    "held_bed",
    "pick_up_bed",
    "place_bed",
    "propose_bed_spawn",
    "sleep_through",
    "use_bed",
    "wait_for_sleep_window",
]
