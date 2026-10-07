"""``nether.arrival``: wait in the portal while the terrain loads, then wall the portal in.

1. In the Nether (F3), stay in the portal ``arrival_wait_ticks`` (the portal does not send the
   player back until it is left and re-entered) while the overlay, the hazard channel and the
   detector settle. The player must be seen standing in a portal block (looking down: the F3
   targeted block; unreadable fails closed with ``nether.perception_unknown``, anything else is
   ``nether.not_in_portal``); only then is the arrival portal proposed to the coordinate book.
2. Step out of the portal: the heading that leaves it (looking straight down shows a portal
   block while the head is still in the portal) gives the portal plane's normal.
3. The portal interior is found by probing the plane (F3 targeted-block ids: ``nether_portal``
   inside, the frame outside).
4. Both faces are closed with ghast-proof blocks only (``NetherRun.ghast_proof_materials``: blast
   resistance at least the fact ``ghast.min_unbreakable_blast_resistance``; cobblestone first;
   none carried is PARTIAL ``nether.portal_unwalled``): the exit face except a 1x2
   doorway column, then the far face, reached by walking round the frame (the walk primitive
   refuses lava, drops and voids, so a far side that is not safe to reach stays open and the
   outcome says so: PARTIAL ``nether.portal_unwalled``).

Evidence: the F3 dimension read in the portal, every placement and the final probes.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.primitives.blocks import CellState, probe_cell
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder, walk_off

from .base import F3, HAZARDS, IN_NETHER, NetherRun, NetherSkill, make_spec
from .cells import GuardedBuilder, keep_open
from .events import PortalWalled
from .geometry import Axis, doorway_cells, portal_faces

NAME = "nether.arrival"
PORTAL_BLOCK = "minecraft:nether_portal"


class ArrivalParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_ticks: int | None = Field(None, ge=0, le=400)
    wall: bool | None = None


async def in_portal(run: NetherRun) -> bool | None:
    """Is the head still in a portal block? Looking straight down from inside a portal block, the
    F3 targeted block is that block; from outside it is the floor."""
    s = await run.snap(F3)
    r = await run.m.aim.look_to(Facing(s.facing.yaw if s.facing is not None else 0.0, 90.0), tol_deg=2.0, stepping=False)
    run.keep(r)
    s = await run.snap(F3)
    if s.targeted_block_id is None:
        return None
    return s.targeted_block_id == PORTAL_BLOCK


async def step_out(run: NetherRun) -> tuple[Heading, BlockPos]:
    """Leave the portal block; returns (the heading out = the plane normal, the portal cell left)."""
    s, pos = await run.position()
    start = feet_block(pos)
    yaw = s.facing.yaw if s.facing is not None else 0.0
    first = Heading.from_yaw(yaw)
    for h in (first, first.opposite, first.left, first.right):
        goal = Vec3(start.x + 0.5 + h.dx * 1.0, pos.y, start.z + 0.5 + h.dz * 1.0)
        r = await run.m.move.walk_to(goal, 0.25)
        run.keep(r)
        if not r.ok:
            continue
        inside = await in_portal(run)
        if inside is False:
            return h, start
    raise SkillFailure("nether.not_in_portal", "no heading leads out of the portal block", partial=bool(run.evidence))


async def portal_interior(run: NetherRun, cell: BlockPos, axis: Axis) -> list[BlockPos]:
    """The portal cells of the plane through ``cell`` along ``axis`` (bounded flood over probes)."""
    step = (1, 0) if axis == "x" else (0, 1)
    found = {cell}
    todo = [cell]
    seen = {cell}
    while todo and len(found) < 21:
        c = todo.pop()
        for dx, dy, dz in ((step[0], 0, step[1]), (-step[0], 0, -step[1]), (0, 1, 0), (0, -1, 0)):
            n = c.offset(dx, dy, dz)
            if n in seen or abs(n.y - cell.y) > 4 or abs((n.x - cell.x) + (n.z - cell.z)) > 4:
                continue
            seen.add(n)
            p = await probe_cell(run.mc, n)
            if p.state is CellState.SOLID and p.block_id == PORTAL_BLOCK:
                found.add(n)
                todo.append(n)
    return sorted(found, key=lambda b: (b.y, b.x, b.z))


async def health_low(run: NetherRun) -> bool:
    """Health is under the risk policy's retreat threshold (unknown counts as low: fail closed)."""
    s = await run.snap()
    run.raise_if_dead(s)
    return s.health is None or s.health < run.risk.retreat_health_hp


async def _close(run: NetherRun, b: Builder, cells: list[BlockPos], stand: BlockPos, outward: Heading) -> list[BlockPos]:
    """Fill ``cells`` from ``stand`` (lowest first). Cells whose only support is the top face of a
    lower face cell are placed from one block higher (a pillar block in ``stand``), after which the
    player steps off ``outward``. Returns the cells that could not be filled."""
    left: list[BlockPos] = []
    await b.goto(stand)
    for c in sorted(cells, key=lambda b: (b.y, b.x, b.z)):
        for attempt in range(2):
            try:
                await b.place(c, stands=[stand])
                break
            except SkillFailure as f:
                if f.reason == "motor.took_damage" and attempt == 0 and not await health_low(run):
                    continue  # a ghast or a stray hit: the wall is the answer, place it again
                if f.reason in ("core.death", "motor.took_damage", "motor.fell", "survival.not_enough_blocks"):
                    raise
                left.append(c)
                break
    if not left:
        return left
    s = await run.snap(F3)
    if s.dimension is Dimension.END:
        return left
    await b.goto(stand)
    r = await run.m.move.pillar_up(1, await b.material())
    run.keep(r)
    if not r.ok:
        return left
    b.mark(stand, True)
    still = list(left)
    for _ in range(3):  # a cell may need its neighbour placed first: repeat while progress is made
        progress = False
        for c in list(still):
            try:
                await b.place(c, stands=())
                still.remove(c)
                progress = True
            except SkillFailure as f:
                if f.reason in ("core.death", "motor.took_damage", "motor.fell", "survival.not_enough_blocks"):
                    raise
        if not still or not progress:
            break
    off = BlockPos(stand.x + outward.dx, stand.y, stand.z + outward.dz)
    r = await walk_off(run, off, tol=0.3)
    if not r.ok:
        run.note(f"step off the pillar: {r.reason}")
    return still


async def _arrival(run: NetherRun, p: ArrivalParams) -> Outcome:
    s = await run.require_nether()
    wait = p.wait_ticks if p.wait_ticks is not None else run.ncfg.arrival_wait_ticks
    if wait:
        await run.mc.wait(wait)
    s = await run.snap(F3, HAZARDS)
    if s.position is None:
        raise SkillFailure("motor.f3_unreadable", "position unknown after the arrival wait")
    arrival = s.position
    inside = await in_portal(run)
    if inside is None:
        raise SkillFailure("nether.perception_unknown", "cannot tell whether the player stands in a portal (F3 targeted block unread)")
    if not inside:
        raise SkillFailure("nether.not_in_portal", f"no portal block under the player at {arrival.x:.1f},{arrival.y:.1f},{arrival.z:.1f}")
    s = await run.snap(F3)
    run.add_evidence([s.f3_evidence(f"arrived in the Nether at {arrival.x:.1f},{arrival.y:.1f},{arrival.z:.1f}, standing in a lit portal")])
    run.propose(s, CoordKind.NETHER_PORTAL, arrival, confidence=1.0, attrs={"arrival": True, "lit": True})
    if not (p.wall if p.wall is not None else run.ncfg.wall_portal):
        return run.succeeded("arrived; terrain loaded (portal walling skipped by request)")
    materials = run.ghast_proof_materials()
    if not materials:
        raise SkillFailure("nether.portal_unwalled", "no ghast-proof building block is configured (or the blast-resistance fact is missing)", partial=True)
    heading, portal_cell = await step_out(run)
    axis: Axis = "z" if heading.dx != 0 else "x"
    interior = await portal_interior(run, portal_cell, axis)
    minus, plus = portal_faces(interior, axis)
    near, far = (plus, minus) if (heading.dx + heading.dz) > 0 else (minus, plus)
    _, pos = await run.position()
    door = doorway_cells(near, feet_block(pos))
    b = GuardedBuilder(run, materials=materials)
    for c in interior:
        b.mark(c, False, PORTAL_BLOCK)
        b.nonsolid.add(c)
    keep_open(b, door)
    out_cell = BlockPos(portal_cell.x + heading.dx * 2, portal_cell.y, portal_cell.z + heading.dz * 2)
    try:
        left = await _close(run, b, [c for c in near if c not in door], out_cell, heading)
    except SkillFailure as f:
        if f.reason != "survival.not_enough_blocks":
            raise
        raise SkillFailure("nether.portal_unwalled", f"no ghast-proof blocks carried ({', '.join(materials)}): {f.detail}", partial=True) from f
    # the far face: walk round the frame (along the plane beyond the frame, then behind it)
    along = Heading.of_delta(1, 0) if axis == "x" else Heading.of_delta(0, 1)
    span = max(abs((c.x - portal_cell.x) + (c.z - portal_cell.z)) for c in interior) + 2
    far_out = BlockPos(portal_cell.x - heading.dx * 2, portal_cell.y, portal_cell.z - heading.dz * 2)
    far_left: list[BlockPos] = list(far)
    reached = False
    for side in (along, along.opposite):
        legs = [
            Vec3(out_cell.x + 0.5 + side.dx * (span + 1), pos.y, out_cell.z + 0.5 + side.dz * (span + 1)),
            Vec3(far_out.x + 0.5 + side.dx * (span + 1), pos.y, far_out.z + 0.5 + side.dz * (span + 1)),
            far_out.feet_center(),
        ]
        ok = True
        for leg in legs:
            r = await run.m.move.walk_to(leg, 0.4)
            run.keep(r)
            if not r.ok:
                ok = False
                break
        if ok:
            reached = True
            try:
                far_left = await _close(run, b, far, far_out, heading.opposite)
            except SkillFailure as f:
                if f.reason != "survival.not_enough_blocks":
                    raise
                run.note(f"far face: ghast-proof blocks ran out ({f.detail})")
            # back to the exit side the same way
            for leg in reversed(legs[:-1]):
                run.keep(await run.m.move.walk_to(leg, 0.4))
            run.keep(await run.m.move.walk_to(out_cell.feet_center(), 0.4))
            break
    unplaced = left + far_left
    s = await run.snap(F3)
    used = tuple(sorted({bid for c in b.placed if (bid := b.cells.ids.get(c)) is not None}))
    run.publish(PortalWalled(skill=run.name, dimension=Dimension.NETHER.value, portal_cell=(portal_cell.x, portal_cell.y, portal_cell.z), axis=axis, doorway=tuple((c.x, c.y, c.z) for c in door), placed=len(b.placed), unplaced=tuple((c.x, c.y, c.z) for c in unplaced), materials=used))
    run.propose(s, CoordKind.NETHER_PORTAL, portal_cell.feet_center(), confidence=1.0, attrs={"arrival": True, "lit": True, "walled": not unplaced, "doorway": [list((c.x, c.y, c.z)) for c in door], "axis": axis})
    run.data.update({"interior": len(interior), "placed": len(b.placed), "unplaced": [(c.x, c.y, c.z) for c in unplaced], "axis": axis, "materials": list(used)})
    if unplaced:
        why = "the far side was not safe to reach" if not reached else "no support for some face cells"
        raise SkillFailure("nether.portal_unwalled", f"{len(unplaced)} face cells open: {why}", partial=True)
    return run.succeeded(f"portal walled: {len(b.placed)} blocks, doorway {door[0]}")


ARRIVAL = NetherSkill(
    make_spec(
        NAME,
        "Stay in the portal while the terrain loads, then wall both portal faces in cobblestone (one doorway)",
        ArrivalParams,
        2400,
        6000,
        tags=(),
        risk=RiskClass.LOW,
        phases=("nether_search",),
        preconditions=(IN_NETHER,),
        milestones=("nether.portal_walled",),
    ),
    _arrival,
)

__all__ = ["ARRIVAL", "ArrivalParams", "in_portal", "portal_interior", "step_out"]

