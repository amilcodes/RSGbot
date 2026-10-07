"""Building the small Nether structures (booth, enderman cell, spawner bunker) from inside.

:func:`build_plan` drives the survival placement solver (:class:`~rsg.skills.survival.Builder`)
over a :class:`~rsg.skills.nether.geometry.StructurePlan`:

1. clear the interior cells (terrain, plants), refusing lava;
2. fill the wall cells, lowest first (the solver adds a foundation under a floating cell);
3. roof: cells with a clickable support from the floor first; otherwise stand raised (on a
   pillar block placed in an interior column, or on a step block of the plan), put crown blocks
   on the wall tops, roof everything the body does not occupy, step down, close the rest from the
   floor, and break the pillar block again;
4. verify: every wall and roof cell seen solid and every interior cell seen passable through the
   F3 targeted-block line (an unknown cell is not verified).

``before_step`` is awaited before every placement or break (the bunker raises its shield there
while a blaze charges). Nothing is assumed: the result lists what was verified.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Awaitable, Callable, Sequence, TypeVar

from rsg.core.units import BlockPos, Dimension
from rsg.motor import MotorAbort
from rsg.motor.geometry import feet_block
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import HIDDEN_REASONS, Builder, walk_off

from .base import F3, NetherRun
from .geometry import BunkerPlan, StructurePlan

Hook = Callable[[], Awaitable[None]]
T = TypeVar("T")


@dataclass
class BuildResult:
    plan: StructurePlan
    placed: int
    broken: int
    unverified: list[BlockPos] = field(default_factory=list)
    leaks: list[BlockPos] = field(default_factory=list)
    block_ids: dict[BlockPos, str | None] = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        return not self.unverified and not self.leaks


def keep_open(b: Builder, cells: Sequence[BlockPos]) -> set[BlockPos]:
    """Stop the placement solver from filling ``cells`` as the foundation of another cell.

    The solver never fills a cell it knows holds lava (its ``lava`` set), so the openings of a
    plan (window, doorway, tunnel) are entered there; nothing ever places into them directly.
    Returns the cells newly entered (the openings, as opposed to real lava the solver saw
    itself): a caller that must break an opening again uses :func:`reopen`, which lifts the
    marker for that one break. (A ``keep_open`` set in the survival Builder is requested in
    docs/modules/skills_nether.md.)
    """
    added: set[BlockPos] = set()
    for c in cells:
        if c not in b.lava:
            b.lava.add(c)
            added.add(c)
    return added


async def reopen(b: Builder, cell: BlockPos, openings: set[BlockPos]) -> None:
    """Break whatever fills the opening ``cell``. The opening marker (see :func:`keep_open`) is
    lifted for the break only, so the solver's lava refusal never fires on a cell that holds no
    lava; a cell the solver itself saw lava in is never in ``openings`` and stays refused."""
    lifted = cell in openings and cell in b.lava
    if lifted:
        b.lava.discard(cell)
    try:
        await b.clear(cell)
    finally:
        if lifted:
            b.lava.add(cell)


def bunker_structure(plan: BunkerPlan, *, sealed: bool = True) -> StructurePlan:
    """The bunker as a :class:`StructurePlan`, raised on the first step block (no pillar).

    ``sealed`` (default) builds the window closed (a filler block, opened by
    :func:`open_window` once the bunker is verified) and orders the cells front first: the
    window column and the tunnel, which face the spawner, go in before the side and back walls,
    so blazes on the spawner side lose sight of the builder as early as possible."""
    raised = plan.raised_stand()
    walls = plan.walls()
    opened = plan.open_cells()
    if sealed:
        walls = walls + [plan.window]
        opened = [c for c in opened if c != plan.window]
        fr = plan.frame

        def order(c: BlockPos) -> tuple[int, int, int, int]:
            f, r, dy = fr.local(c)
            if f >= 1:
                # front section, the window column first: its sill, then the filler that cuts the
                # line from the spawner, then the side walls; then the tunnel columns
                return (0, -f, 1 if r else 0, dy)
            return (1, dy, -(abs(f) + abs(r)), 0)

        walls.sort(key=order)
    return StructurePlan(
        frame=plan.frame,
        walls=walls,
        roof=plan.roof(),
        open=opened,
        stands=[plan.fight, plan.nook],
        raise_at=raised,
        raise_by_pillar=False,
        step_down=plan.fight,
        remove_after=[],
        crown_candidates=plan.crown_candidates(),
    )


async def _noop() -> None:
    return None


REFUSED_LOOK = "motor.refused_enderman_look"


class GuardedBuilder(Builder):
    """The survival placement solver, patient with endermen: a probe, placement, break or walk
    refused because an enderman wandered under the crosshair (the motor pitched down,
    ``gate.enderman.never_look_at_head``) is retried after ``enderman_wait_ticks``, so the plan
    keeps its order (a corner block must go in before the walls beside it hide its support)."""

    enderman_retries: int = 8
    enderman_wait_ticks: int = 30

    async def _patient(self, fn: Callable[..., Awaitable[T]], *a: object, **kw: object) -> T:
        for i in range(self.enderman_retries + 1):
            try:
                return await fn(*a, **kw)
            except MotorAbort as abort:
                if abort.result.reason != REFUSED_LOOK or i == self.enderman_retries:
                    self.run.keep(abort.result)
                    raise SkillFailure.from_motor(abort.result, partial=bool(self.run.evidence)) from abort
            except SkillFailure as f:
                if f.reason != REFUSED_LOOK or i == self.enderman_retries:
                    raise
            self.run.note("waiting for an enderman to leave the line of work")
            await self.run.mc.wait(self.enderman_wait_ticks)
        raise AssertionError("unreachable")  # pragma: no cover

    async def probe(self, cell: BlockPos, *, refresh: bool = False) -> bool | None:
        return await self._patient(super().probe, cell, refresh=refresh)

    async def place(self, cell: BlockPos, *, stands: Sequence[BlockPos] = (), item: str | None = None, _depth: int = 0) -> bool:
        return await self._patient(super().place, cell, stands=stands, item=item, _depth=_depth)

    async def clear(self, cell: BlockPos, *, tool: str | None = None) -> None:
        await self._patient(super().clear, cell, tool=tool)

    async def goto(self, stand: BlockPos, *, tol: float = 0.25) -> None:
        await self._patient(super().goto, stand, tol=tol)


class PlanBuilder:
    """One build of one plan (see the module docstring)."""

    def __init__(self, run: NetherRun, plan: StructurePlan, *, materials: Sequence[str], before_step: Hook | None = None, builder: Builder | None = None) -> None:
        self.run = run
        self.plan = plan
        self.b = builder or GuardedBuilder(run, materials=tuple(materials))
        self.hook: Hook = before_step or _noop
        self.openings: set[BlockPos] = set()
        """The plan's openings marked for the solver (:func:`keep_open`), never real lava."""

    async def _place(self, cell: BlockPos, stands: Sequence[BlockPos]) -> bool:
        await self.hook()
        return await self.b.place(cell, stands=stands)

    async def clear_interior(self) -> None:
        b = self.b
        _, feet, here = await b.feet()
        body = b.body_at(feet)
        for cell in body:
            b.mark(cell, False)
        pending = [c for c in self.plan.open if c not in body]
        for _ in range(3):
            deferred: list[BlockPos] = []
            for cell in pending:
                st = await b.probe(cell)
                if cell in b.lava:
                    raise SkillFailure("survival.lava_in_plan", f"lava in {cell}", partial=bool(self.run.evidence))
                if st is True or cell in b.nonsolid:
                    try:
                        await self.hook()
                        await b.clear(cell)
                    except SkillFailure as f:
                        if f.reason not in HIDDEN_REASONS:
                            raise
                        deferred.append(cell)
                elif st is None:
                    b.cells.forget(cell)
                    deferred.append(cell)
            if not deferred or len(deferred) == len(pending):
                pending = deferred
                break
            pending = deferred
        if pending:
            raise SkillFailure("survival.cell_unknown", f"cannot see interior cell {pending[0]}", partial=bool(self.run.evidence))

    async def walls(self) -> None:
        stands = list(self.plan.stands)
        remaining = list(self.plan.walls)
        for _ in range(3):
            progress = False
            for cell in list(remaining):
                try:
                    await self._place(cell, stands)
                    remaining.remove(cell)
                    progress = True
                except SkillFailure as f:
                    if f.reason != "survival.cell_unplaceable":
                        raise
            if not remaining or not progress:
                break
        if remaining:
            raise SkillFailure("survival.cell_unplaceable", f"wall cell {remaining[0]} has no support", partial=bool(self.run.evidence))

    async def roof(self) -> BlockPos | None:
        """Roof the plan; returns the pillar cell when one was placed (and broken again)."""
        b = self.b
        plan = self.plan
        todo = [c for c in plan.roof if await b.probe(c) is not True]
        # 1. from the floor: cells with a clickable support (a ceiling above, terrain or walls
        #    reaching roof level); the solver probes the unknown neighbours itself
        for _ in range(2):
            progress = False
            for cell in list(todo):
                try:
                    await self._place(cell, plan.stands)
                    todo.remove(cell)
                    progress = True
                except SkillFailure as f:
                    if f.reason != "survival.cell_unplaceable":
                        raise
            if not todo or not progress:
                break
        if not todo:
            return None
        # 2. stand raised: on a pillar block in an interior column, or on a step block of the plan
        if plan.raise_at is None:
            raise SkillFailure("survival.cell_unplaceable", f"no roof support for {todo[0]} and no raised stand", partial=bool(self.run.evidence))
        s = await self.run.snap(F3)
        if s.dimension is Dimension.END:
            raise SkillFailure("survival.cell_unplaceable", "no pillar in the End (gate.dragon.never_on_pillar_while_flying)", partial=bool(self.run.evidence))
        pillar: BlockPos | None = None
        if plan.raise_by_pillar:
            await b.goto(plan.raise_at)
            item = await b.material()
            await self.hook()
            r = await self.run.m.move.pillar_up(1, item)
            self.run.require(r)
            pillar = plan.raise_at
            b.mark(pillar, True, item)
            b.placed.append(pillar)
        else:
            await self.hook()
            r = await self.run.m.move.walk_to(plan.raise_at.feet_center(), 0.25, sneak=False, allow_jump=True)
            self.run.keep(r)
            _, feet, here = await b.feet()
            if here != plan.raise_at:
                raise SkillFailure("motor.no_progress", f"could not stand on the step at {plan.raise_at} (feet in {here})", partial=bool(self.run.evidence))
        _, feet, _ = await b.feet()
        body = b.body_at(feet)
        saved = b.sneak
        b.sneak = False
        try:
            # the body's own column and the step-down column stay open (the step down needs headroom)
            keep_open = {(c.x, c.z) for c in body} | ({(plan.step_down.x, plan.step_down.z)} if plan.step_down is not None else set())
            raised_todo = [c for c in todo if (c.x, c.z) not in keep_open]
            # every roof cell closed later from the floor needs a crown beside it now (a crown's
            # top face, which it is placed on, is visible only from up here)
            for cell in [c for c in todo if (c.x, c.z) in keep_open]:
                if not self._has_roof_level_support(cell, todo):
                    await self._crown([cell])
            guard = 0
            while raised_todo and guard < 4 * len(plan.roof) + 8:
                guard += 1
                _, feet, _ = await b.feet()
                eye = b.click_eye(feet)
                ready = [c for c in raised_todo if b._visible_supports(c, eye, known_only=True)]
                if ready:
                    fr = plan.frame
                    cell = max(ready, key=lambda c: (abs(fr.local(c)[0]) + abs(fr.local(c)[1]), c.x, c.z))
                    await self._place(cell, ())
                    raised_todo.remove(cell)
                    todo.remove(cell)
                    continue
                if not await self._crown(raised_todo):
                    break
        finally:
            b.sneak = saved
        # 3. step down and close the rest from the floor
        if plan.step_down is not None:
            r = await walk_off(self.run, plan.step_down, tol=0.12, enclosed=True)
            if not r.ok:
                raise SkillFailure.from_motor(r, partial=True)
            s = await self.run.snap(F3)
            if s.position is not None and feet_block(s.position) != plan.step_down:
                # still on the edge of the raised block (the hitbox touches it): one more short walk
                r = await walk_off(self.run, plan.step_down, tol=0.05, enclosed=True)
                s = await self.run.snap(F3)
            if s.position is None or feet_block(s.position) != plan.step_down:
                raise SkillFailure("motor.no_progress", f"did not step down to {plan.step_down} (at {s.position}, walk {r.reason} {r.detail})", partial=True)
        stands = [c for c in plan.stands if c != pillar]
        for cell in list(todo):
            try:
                await self._place(cell, stands)
            except SkillFailure as f:
                if f.reason != "survival.cell_unplaceable":
                    raise
                if not await self._crown([cell]):
                    raise
                await self._place(cell, stands)
            todo.remove(cell)
        for cell in plan.remove_after:
            if b.solid(cell) is True:
                await self.hook()
                await b.clear(cell)
        return pillar

    def _has_roof_level_support(self, cell: BlockPos, todo: list[BlockPos]) -> bool:
        """A same-level neighbour of ``cell`` is solid already (a crown, terrain or a placed roof cell)."""
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            n = cell.offset(dx, 0, dz)
            if n not in todo and self.b.solid(n) is True:
                return True
        return False

    async def _crown(self, roof_cells: list[BlockPos]) -> bool:
        """Place one crown block (roof level, on a wall top) beside one of ``roof_cells``."""
        b = self.b
        cands = [c for c in self.plan.crown_candidates if b.solid(c) is not True]
        for cell in roof_cells:
            near = [c for c in cands if abs(c.x - cell.x) + abs(c.z - cell.z) == 1 and c.y == cell.y]
            for k in near:
                try:
                    await self._place(k, ())
                except SkillFailure as f:
                    if f.reason != "survival.cell_unplaceable":
                        raise
                    continue
                return True
        return False

    async def verify(self) -> BuildResult:
        b = self.b
        plan = self.plan
        # a verification on its own (a later check of a built cell) protects the openings too:
        # the repair's foundation search must never fill one
        self.openings |= keep_open(b, [c for c in plan.open if c not in plan.stands])
        _, feet, _ = await b.feet()
        body = b.body_at(feet)
        unverified: list[BlockPos] = []
        leaks: list[BlockPos] = []
        for cell in plan.solid:
            # always look again: a later break (a fast-mined block can take the one behind it
            # with it) may have opened a cell that was seen solid when placed
            cached = b.solid(cell)
            st = await b.probe(cell, refresh=True)
            if st is None and cached is True:
                st = True  # occluded now; seen solid at placement and no break aimed at it since
            if st is None:
                unverified.append(cell)
            elif st is False:
                leaks.append(cell)
        for cell in plan.open:
            if cell in body:
                continue
            st = b.solid(cell)
            if st is None:
                st = await b.probe(cell)
            if st is True:
                # the solver may have filled an opening as the foundation of a crown (or a mob
                # pushed a block in): open it again
                try:
                    await self.hook()
                    await reopen(b, cell, self.openings)
                    st = await b.probe(cell, refresh=True)
                except SkillFailure as f:
                    if f.reason not in HIDDEN_REASONS:
                        raise
                if st is not False:
                    leaks.append(cell)
        ids = {c: b.cells.ids.get(c) for c in plan.solid}
        return BuildResult(plan, len(b.placed), len(b.broken), unverified, leaks, ids)

    async def build(self) -> BuildResult:
        self.run.data["build_step"] = "interior"
        await self.clear_interior()
        self.openings |= keep_open(self.b, [c for c in self.plan.open if c not in self.plan.stands])
        await self.b.goto(self.plan.stands[0])
        self.run.data["build_step"] = "walls"
        await self.walls()
        self.run.data["build_step"] = "roof"
        await self.roof()
        self.run.data["build_step"] = "verify"
        res = await self.verify()
        if res.leaks:
            res = await self.repair(res)
        return res

    async def repair(self, res: BuildResult) -> BuildResult:
        """Fill wall and roof cells found open by the verification, then verify again."""
        self.run.data["build_step"] = "repair"
        solid = set(self.plan.solid)
        holes = [c for c in res.leaks if c in solid]
        if not holes:
            return res
        _, _, feet = await self.b.feet()
        for cell in holes:
            try:
                await self._place(cell, [feet])
            except SkillFailure as f:
                if f.reason not in HIDDEN_REASONS and f.reason != "survival.cell_unplaceable":
                    raise
                self.run.note(f"repair {cell}: {f.reason}")
        self.run.data["repaired"] = [(c.x, c.y, c.z) for c in holes]
        return await self.verify()


async def open_window(run: NetherRun, plan: BunkerPlan, *, materials: Sequence[str], before_step: Hook | None = None) -> bool:
    """Break the window filler of a sealed bunker and check, by looking, that the window is open."""
    b = GuardedBuilder(run, materials=tuple(materials))
    if before_step is not None:
        await before_step()
    st = await b.probe(plan.window, refresh=True)
    if st is True:
        await b.clear(plan.window)
        st = await b.probe(plan.window, refresh=True)
    return st is False


async def build_plan(run: NetherRun, plan: StructurePlan, *, materials: Sequence[str], before_step: Hook | None = None) -> BuildResult:
    """Build ``plan`` around the player (see the module docstring)."""
    return await PlanBuilder(run, plan, materials=materials, before_step=before_step).build()


RETRY_REASONS = frozenset({"motor.refused_enderman_look", "motor.took_damage", "motor.aim_not_converged", "motor.place_unverified", "motor.no_progress"})
"""Build interruptions worth another attempt: an enderman wandered under the crosshair (the motor
looked down), a hit, or a placement the next look will verify. Everything else ends the build."""


async def build_plan_retrying(run: NetherRun, plan: StructurePlan, *, materials: Sequence[str], before_step: Hook | None = None, attempts: int = 5, wait_ticks: int = 60) -> BuildResult:
    """:func:`build_plan` with the same placement solver re-run after a retryable interruption
    (:data:`RETRY_REASONS`); the cells already placed are probed again, never assumed. Health
    under the risk policy's retreat threshold ends the attempts. Each attempt starts a fresh
    placement solver (its cell map is re-read: nothing from the interrupted attempt is trusted)."""
    last: SkillFailure | None = None
    for i in range(max(1, attempts)):
        try:
            try:
                return await PlanBuilder(run, plan, materials=materials, before_step=before_step).build()
            except MotorAbort as abort:
                run.keep(abort.result)
                raise SkillFailure.from_motor(abort.result, partial=bool(run.evidence)) from abort
        except SkillFailure as f:
            if f.reason not in RETRY_REASONS:
                raise
            last = f
            run.note(f"build attempt {i + 1}: {f.reason}")
            s = await run.snap(F3)
            run.raise_if_dead(s)
            hp = (await run.snap()).health
            if hp is not None and hp < run.risk.retreat_health_hp:
                raise
            await run.mc.wait(wait_ticks)  # let the wandering mob move off the line of work
    assert last is not None
    raise last



__all__ = ["RETRY_REASONS", "BuildResult", "PlanBuilder", "build_plan", "build_plan_retrying", "GuardedBuilder", "open_window", "bunker_structure", "keep_open", "reopen"]
