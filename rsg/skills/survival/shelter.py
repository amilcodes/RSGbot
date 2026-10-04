"""Building, verifying and opening the box shelter (INV-F geometry).

:func:`build_box_shelter` closes a 3x3-interior, 2-high, roofed box around the player's
cell (see :mod:`rsg.skills.survival.geometry`), whatever is there already:

1. probe the floor under the interior and fill holes;
2. probe the interior and clear what blocks it (terrain bumps, an old 1x1 cell's walls,
   plants), stopping on lava;
3. probe the wall ring and fill every cell that is not solid;
4. roof: probe the roof cells; existing solid roof blocks are seeds. Without a seed the
   player pillars one block up in the centre, places a crown block on top of the wall, roofs
   every column but the step-down column and the pillar column from up there, steps down,
   and closes the last two from the floor;
5. verify: flood-fill the air pocket over the probed cell map. The shelter is reported
   sealed only when every boundary cell was seen solid (F3 targeted block or a verified
   placement) and the pocket stays inside the box.

The result carries the geometry for the ``survival.enclosure`` signal (walled in, roofed,
interior 3 wide and 2 high, walls at least 1 thick) and publishes ``survival.shelter_built``.

Ghast fire (Nether): netherrack and dirt do not survive a fireball; blocks with a blast
resistance of at least ``ghast.min_unbreakable_blast_resistance`` do. In the Nether the
ghast-proof materials are used first, and the result reports ``ghast_proof`` (every wall and
roof cell seen as a ghast-proof block), so a netherrack box is never mistaken for one that
holds against ghasts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from rsg.core.units import BlockPos, Dimension
from rsg.motor.context import F3
from rsg.motor.geometry import feet_block

from .base import SkillFailure, SurvivalRun
from .builder import HIDDEN_REASONS, Builder, center, walk_off
from .events import ShelterBuilt, ShelterOpened
from .geometry import ShelterPlan, check_enclosure, roof_order, wall_thickness


@dataclass
class ShelterResult:
    plan: ShelterPlan
    dimension: Dimension
    sealed: bool
    placed: int
    broken: int
    pillar: BlockPos | None
    wall_thickness: int
    verified_tick: int | None
    ghast_proof: bool | None = None
    """Every wall and roof cell is a block that survives ghast fireballs (None: not checked)."""

    def enclosure_payload(self) -> dict[str, object]:
        """The ``survival.enclosure`` payload (gates ``Enclosure`` + ``interior_width_blocks``)."""
        return {
            "walled_in": self.sealed,
            "roofed": self.sealed,
            "interior_height_blocks": float(self.plan.height),
            "wall_thickness_blocks": int(self.wall_thickness),
            "interior_width_blocks": float(self.plan.width),
        }


def _triple(b: BlockPos) -> tuple[int, int, int]:
    return (b.x, b.y, b.z)


async def build_box_shelter(run: SurvivalRun, *, builder: Builder | None = None, remove_pillar: bool | None = None, keep: Iterable[BlockPos] = ()) -> ShelterResult:
    """Close the box shelter around the player (see the module docstring).

    ``remove_pillar`` (default: ``SurvivalConfig.shelter_remove_pillar``) breaks the one-block
    pillar a roof without a seed needs, freeing the whole 3x3 floor (room for a bed).
    ``keep``: solid cells that must not be broken (a bed that is the respawn point). In the
    interior they are left standing and never stood on; in the wall ring they count as wall
    (walls are only placed). The step-down cell must not be one of them.
    """
    b = builder or Builder(run)
    s = await run.snap(F3)
    dim = s.dimension
    if dim is None:
        raise SkillFailure("survival.perception_unknown", "dimension unknown (F3)")
    proof = run.cfg.ghast_proof_blocks
    if dim is Dimension.NETHER:
        # ghast-proof blocks first (a stable sort keeps the preference order within each group)
        b.materials = tuple(sorted(b.materials, key=lambda m: not run.facts.ghast_proof(m, proof)))
    here = await center(run)
    plan = ShelterPlan(here, run.cfg.shelter_interior_half_width, run.cfg.shelter_interior_height)
    kept = {c for c in keep if c in set(plan.interior) | set(plan.boundary)}
    if plan.step_down_cell() in kept or here in kept:
        raise SkillFailure("survival.cell_unplaceable", f"a cell to keep ({plan.step_down_cell()}) is where the player must stand", partial=bool(run.evidence))
    for c in kept:
        if b.solid(c) is not True:
            await b.probe(c)
        if b.solid(c) is not True:
            raise SkillFailure("survival.cell_unknown", f"cell to keep {c} not seen solid", partial=bool(run.evidence))
        # a bed stands on its floor cell (it was placed against it): solid, though the bed hides it
        under = c.offset(0, -1, 0)
        if b.solid(under) is not True:
            b.mark(under, True, b.cells.ids.get(under))
    inside_floor = [c for c in plan.interior if c.y == here.y and c not in kept]
    player_cells = {here, here.offset(0, 1, 0)}
    b.mark(here, False)
    b.mark(here.offset(0, 1, 0), False)
    b.mark(here.offset(0, -1, 0), True)  # standing on it (F3 feet at an integer height on this cell)

    # 1. interior: clear terrain, plants and old walls (nearest columns first, both levels);
    #    cells hidden behind not-yet-cleared ones are looked at again on a later pass
    run.data["shelter_step"] = "interior"
    pending = sorted((c for c in plan.interior if c not in player_cells and c not in kept), key=lambda c: (abs(c.x - here.x) + abs(c.z - here.z), c.y, c.x, c.z))
    for _ in range(3):
        deferred: list[BlockPos] = []
        for cell in pending:
            st = await b.probe(cell)
            if cell in b.lava:
                raise SkillFailure("survival.lava_in_plan", f"lava in the shelter at {cell}", partial=bool(run.evidence))
            if st is True or cell in b.nonsolid:
                try:
                    await b.clear(cell)
                except SkillFailure as f:
                    if f.reason not in HIDDEN_REASONS:
                        raise
                    deferred.append(cell)  # seen, but not reachable through the blocks in front yet
            elif st is None:
                b.cells.forget(cell)
                deferred.append(cell)
        if not deferred or len(deferred) == len(pending):
            pending = deferred
            break
        pending = deferred
    if pending:
        raise SkillFailure("survival.cell_unknown", f"cannot see interior cell {pending[0]}", partial=bool(run.evidence))
    # 2. floor under the interior
    run.data["shelter_step"] = "floor"
    await b.goto(here)
    holes = [cell for cell in plan.floor if await b.probe(cell) is not True]
    await b.place_all(holes, stands=inside_floor)
    # 3. wall ring, bottom layer first
    run.data["shelter_step"] = "walls"
    await b.place_all(plan.walls, stands=inside_floor)
    # 4. roof
    run.data["shelter_step"] = "roof"
    await b.goto(here)
    pillar = await _roof(run, b, plan, inside_floor, run.cfg.shelter_remove_pillar if remove_pillar is None else remove_pillar)
    # 5. verify the pocket
    run.data["shelter_step"] = "verify"
    for cell in plan.boundary + plan.interior:
        if b.solid(cell) is None:
            await b.probe(cell)
    _, feet, now_here = await b.feet()
    check = check_enclosure(b.body_at(feet), b.solid, plan.region, max_cells=len(plan.interior) + 8)
    sealed = check.sealed is True
    thick = wall_thickness(plan, b.solid)
    shell_ids = [b.cells.ids.get(c) for c in [*plan.walls, *plan.roof]]
    ghast_proof = all(isinstance(i, str) and run.facts.ghast_proof(i, proof) for i in shell_ids)
    res = ShelterResult(plan, dim, sealed, len(b.placed), len(b.broken), pillar, thick, run.now_tick(), ghast_proof)
    lo, hi = plan.interior_bounds()
    run.data["shelter"] = {
        "center": _triple(plan.center),
        "sealed": sealed,
        "placed": len(b.placed),
        "broken": len(b.broken),
        "pillar": _triple(pillar) if pillar else None,
        "ghast_proof": ghast_proof,
        "leaks": [_triple(c) for c in check.leaks][:8],
        "unknown": [_triple(c) for c in check.unknown][:8],
    }
    run.data["enclosure"] = res.enclosure_payload()
    if not sealed:
        detail = f"leaks {[_triple(c) for c in check.leaks][:4]}, unknown {[_triple(c) for c in check.unknown][:4]}"
        raise SkillFailure("survival.shelter_incomplete", detail, partial=bool(run.evidence))
    run.publish(
        ShelterBuilt(
            skill=run.name,
            dimension=dim.value,
            center=_triple(plan.center),
            interior_min=_triple(lo),
            interior_max=_triple(hi),
            interior_width_blocks=plan.width,
            interior_height_blocks=plan.height,
            wall_thickness_blocks=thick,
            roofed=True,
            walled_in=True,
            placed=len(b.placed),
            broken=len(b.broken),
            pillar=_triple(pillar) if pillar else None,
            verified_tick=res.verified_tick,
            ghast_proof=ghast_proof,
        )
    )
    return res


async def _roof(run: SurvivalRun, b: Builder, plan: ShelterPlan, inside_floor: list[BlockPos], remove_pillar: bool) -> BlockPos | None:
    """Roof the interior; returns the pillar cell if one was needed."""
    seeds = [c for c in plan.roof if await b.probe(c) is True]
    if len(seeds) == len(plan.roof):
        return None
    # leaves and plants in the roof seal nothing and hide the wall tops: clear them from the floor
    for c in plan.roof:
        if c in b.nonsolid:
            await b.clear(c)
    if seeds:
        for cell in roof_order(plan, seeds):
            if b.solid(cell) is not True:
                await b.place(cell, stands=inside_floor)
        return None
    # no seed: pillar in the centre, crown seed on the wall, roof from above
    s = await run.snap(F3)
    if s.dimension is Dimension.END:
        raise SkillFailure("survival.cell_unplaceable", "no roof seed and no pillar in the End (gate.dragon.never_on_pillar_while_flying)", partial=bool(run.evidence))
    item = await b.material()
    r = await run.m.move.pillar_up(1, item)
    run.require(r)
    pillar = plan.center
    b.mark(pillar, True, item)
    b.placed.append(pillar)
    q = plan.step_down_cell()
    q_roof = q.offset(0, plan.height, 0)
    p_roof = plan.center.offset(0, plan.height, 0)
    # from the pillar the (sneaking) eye is above the wall tops: crown blocks go on them. From
    # the centre column a roof corner can only be clicked against a crown block outside it, so
    # one crown per corner goes on first, while no roof block hides the wall tops yet.
    saved = b.sneak
    b.sneak = False
    try:
        todo = [c for c in plan.roof if c not in (q_roof, p_roof)]
        corners = [c for c in todo if abs(c.x - pillar.x) == plan.half and abs(c.z - pillar.z) == plan.half]
        for corner in corners:
            if b.solid(corner) is not True:
                await _place_crown(b, plan, [corner])
        while todo:
            _, feet, _ = await b.feet()
            eye = b.click_eye(feet)
            ready = [c for c in todo if b._visible_supports(c, eye, known_only=True)]
            if ready:
                # farthest first: a near roof block would hide the supports of the cells beyond it
                cell = max(ready, key=lambda c: (abs(c.x - pillar.x) + abs(c.z - pillar.z), -c.x, -c.z))
                await b.place(cell, stands=())
                todo.remove(cell)
                continue
            # no roof cell has a clickable support: put a crown block on the wall next to one
            if not await _place_crown(b, plan, todo):
                raise SkillFailure("survival.cell_unplaceable", f"no crown block could be placed for {todo[0]}", partial=bool(run.evidence))
    finally:
        b.sneak = saved
    # step down into the step-down column, then close it and the pillar column from the floor
    r = await walk_off(run, q, enclosed=True)  # inside the verified wall ring
    if not r.ok:
        raise SkillFailure.from_motor(r, partial=True)
    s = await run.snap(F3)
    if s.position is None or feet_block(s.position) != q:
        raise SkillFailure("motor.no_progress", f"did not step down to {q}", partial=True)
    stands = [c for c in inside_floor if c != plan.center]
    await b.place(q_roof, stands=stands)
    await b.place(p_roof, stands=stands)
    if remove_pillar:
        await b.clear(pillar)
        await b.goto(plan.center)  # walk over the dropped block
        return None
    return pillar


async def _place_crown(b: Builder, plan: ShelterPlan, roof_cells: list[BlockPos]) -> bool:
    """Place one crown block (roof level, on top of the wall) beside a roof cell still to place."""
    interior_cols = {(c.x, c.z) for c in plan.roof}
    for cell in roof_cells:
        for k in (cell.offset(1, 0, 0), cell.offset(-1, 0, 0), cell.offset(0, 0, 1), cell.offset(0, 0, -1)):
            if (k.x, k.z) in interior_cols or b.solid(k) is True:
                continue
            try:
                await b.place(k, stands=())
            except SkillFailure as f:
                if f.reason != "survival.cell_unplaceable":
                    raise
                continue
            return True
    return False


MAX_DOOR_LAYERS = 3
"""Wall layers a doorway is cut through (the ring plus terrain making it thicker)."""


async def open_shelter(run: SurvivalRun, plan: ShelterPlan, *, builder: Builder | None = None) -> list[BlockPos]:
    """Break a 1-wide, 2-high doorway through the wall (east side) and publish the opening.

    Each door cell is looked at again after clearing and must read passable; a wall thicker
    than the ring (terrain) is cut layer by layer until a fully passable layer is seen outside
    it. ``survival.shelter_opened`` is published only then (the enclosure signal ends with it).
    """
    b = builder or Builder(run)
    s = await run.snap(F3)
    inside = plan.center.offset(plan.half, 0, 0)
    if b.solid(inside) is True:
        inside = plan.center
    await b.goto(inside)
    door: list[BlockPos] = []
    through = False
    for k in range(1, MAX_DOOR_LAYERS + 2):
        layer = [plan.center.offset(plan.half + k, dy, 0) for dy in range(plan.height)]
        states = [await b.probe(c, refresh=True) for c in reversed(layer)]
        if k > 1 and all(st is False and c not in b.nonsolid for st, c in zip(states, reversed(layer))):
            through = True  # a free layer outside the cut: the doorway leads out
            break
        if k > MAX_DOOR_LAYERS:
            break
        for cell, st in zip(reversed(layer), states):
            if st is True or cell in b.nonsolid:
                await b.clear(cell)
                st = await b.probe(cell, refresh=True)
            if st is None:
                raise SkillFailure("survival.cell_unknown", f"door cell {cell} unreadable after clearing", partial=bool(run.evidence))
            if st is not False:
                raise SkillFailure("survival.shelter_incomplete", f"door cell {cell} still solid", partial=bool(run.evidence))
            door.append(cell)
    if not through:
        raise SkillFailure("survival.shelter_incomplete", f"no passable cell found beyond {MAX_DOOR_LAYERS} wall layers", partial=bool(run.evidence))
    if s.dimension is not None:
        run.publish(ShelterOpened(skill=run.name, dimension=s.dimension.value, center=_triple(plan.center), opening=tuple(_triple(c) for c in door)))
    run.data["opening"] = [_triple(c) for c in door]
    return door


__all__ = ["ShelterResult", "build_box_shelter", "open_shelter"]
