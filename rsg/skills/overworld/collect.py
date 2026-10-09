"""R4: one any-stance collect loop (``commander.collect_loop``; docs/STUDY_EARLY_GAME.md section 6).

It replaces the per-target body of ``kit.gather_item`` when the flag is on, for every gathered block (logs, stone, ores,
gravel). There is no tree-specific code: no ``reach_trunk``, no ``trunk_base``, no 3.2 b horizontal stand limit.

1. **Targets** are known cells of the wanted blocks: a pointed seed (``gather ... at=x,y,z``), the request's targets
   (R2), the cells of the last camera scan (all of them, not only the first: a failed target does not cost a new scan),
   and the column above and below each broken block. The camera scan runs only when none are left. Each target gets
   one F3 probe before use unless this attempt's own scan or probe just saw it. Blacklisted cells are never chosen.
2. **Order.** The column of the last broken block first (below, then above), else the nearest by eye distance. From
   the stance, a target is swapped for the lowest wanted cell under it that is also within reach: a column is dug
   from the bottom so every drop falls to the ground (a drop resting on a lower block is out of pickup reach). This
   holds for any block, not only trees.
3. **Stance** (:func:`.common.take_stance`): here when the target is within the 1.16 reach (fact ``player.block_reach``,
   eye to the nearest point of the box, minus ``collect_reach_margin``); else the cheapest stance from
   :func:`.common.reach_stances` (level, then one up or up to three down with a probed floor, then a one-block pillar).
4. **Leaves and other soft blocks are ordinary breaks**: whatever soft block the crosshair stops on before the target
   (:func:`.common.clear_sightline` with the reach rule) or the walk to the stance runs into is broken, and counted as a
   soft break (never against the break budget).
5. **Break, then the drop**: R5's tracker with ``pending_drops`` (up to ``drop_pending_max`` pending while the landing
   cells are within pickup range of the stance), today's ``collect_drop`` otherwise.
6. **Stop** by ``run.progress`` (R3): count met, fruitless routes in a row (a route that could not reach or break its
   target blacklists that target), the break budget, the IGT cap. No targets after the explore legs ends with
   ``NO_TARGET_IN_VIEW``, or ``NO_STANCE_IN_REACH`` when the only targets left had no stance.

With R2 the loop's state lives in the request (``request.targets``, ``request.blacklist``, ``collect.*``,
``gather.legs``, the last scan), so a re-issued gather resumes where the last attempt was cut.
"""

from __future__ import annotations

import math
from typing import Any

from rsg.core.units import BlockPos, Vec3
from rsg.motor.primitives.blocks import CellState
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure

from .base import FieldRun
from .common import break_block, clear_sightline, in_reach_here, take_stance
from .wear import wear_stop

Cell = tuple[int, int, int]


def _t(c: BlockPos) -> Cell:
    return (c.x, c.y, c.z)


class _Targets:
    """Known target cells (``request.targets`` with R2): verified by one F3 probe before use, never trusted blind."""

    def __init__(self, run: FieldRun, blocks: list[str], cells: list[Cell], opened: set[Cell], pol: Any) -> None:
        self.run, self.blocks, self.cells, self.opened, self.pol = run, blocks, cells, opened, pol
        self.seen: dict[Cell, str] = {}  # cells this attempt saw on F3 (scan, probe): no second probe

    def add(self, c: BlockPos | Cell, *, front: bool = False, seen_id: str | None = None) -> None:
        t = c if isinstance(c, tuple) else _t(c)
        if t in self.opened or self.pol.blacklisted(t):
            return
        if t in self.cells:
            self.cells.remove(t)
        if front:
            self.cells.insert(0, t)
        else:
            self.cells.append(t)
        if seen_id is not None:
            self.seen[t] = seen_id

    def live(self) -> list[Cell]:
        return [c for c in self.cells if c not in self.opened and not self.pol.blacklisted(c)]

    async def verify(self, t: Cell, default: str) -> str | None:
        """The block id when ``t`` still holds a wanted block (one probe unless just seen); ``default`` when the probe
        could not see it (occluded by leaves, unreadable: unknown is not gone; the stance and the line of sight decide);
        None when it is gone (empty, or another block): dropped."""
        if t in self.seen:
            return self.seen.pop(t)  # seen once by this attempt's scan: used once, probed if it comes back
        p = await self.run.m.blocks.probe(BlockPos(*t))
        if p.state is CellState.SOLID and p.block_id in self.blocks:
            return str(p.block_id)
        if p.state in (CellState.OCCLUDED, CellState.UNKNOWN):
            return default
        return None

    async def next(self, last: Cell | None) -> tuple[BlockPos, str] | None:
        """The next target: the last broken block's column first (below, then above), else the nearest by eye."""
        while True:
            live = self.live()
            if not live:
                return None
            pick: Cell | None = None
            if last is not None:
                for dy in (-1, 1):
                    c = (last[0], last[1] + dy, last[2])
                    if c in live:
                        pick = c
                        break
            if pick is None:
                lp = self.run.mc.last
                pos = lp.position if lp is not None else None
                if pos is None:
                    pick = live[0]
                else:
                    eye = self.run.mc.eye(pos)
                    pick = min(live, key=lambda c: Vec3(c[0] + 0.5, c[1] + 0.5, c[2] + 0.5).distance(eye))
            self.cells.remove(pick)
            bid = await self.verify(pick, self.blocks[0])
            if bid is not None:
                return BlockPos(*pick), bid


async def _lowest_in_reach(run: FieldRun, cell: BlockPos, bid: str, blocks: list[str], targets: _Targets, opened: set[Cell]) -> tuple[BlockPos, str]:
    """From the stance: the lowest wanted cell in ``cell``'s column that is also within reach, down to the feet level
    (one probe per level). Any column is dug from the bottom, so drops fall to the ground."""
    _, feet = await run.feet()
    floor_y = math.floor(feet.y + 1e-3)
    low, low_id = cell, bid
    for _ in range(4):
        if low.y <= floor_y:
            break
        below = low.offset(0, -1, 0)
        if _t(below) in opened or targets.pol.blacklisted(_t(below)):
            break
        p = await run.m.blocks.probe(below)  # always a fresh probe: the column may have changed (a walk broke it)
        if p.state is not CellState.SOLID or p.block_id not in blocks:
            break
        b_id = str(p.block_id)
        if not in_reach_here(run, feet, below, margin=0.0):
            break
        targets.add(low)  # the higher one stays a known target (column above, next)
        low, low_id = below, b_id
    if low != cell:
        run.trace(f"{cell.x},{cell.y},{cell.z}: the lowest wanted cell of its column in reach, {low.x},{low.y},{low.z}, first")
    return low, low_id


async def collect_loop(run: FieldRun, item: str, n: int, *, source: str, blocks: list[str], counted: list[str], tool: str | None, req: Any = None, at: BlockPos | None = None) -> int:
    """Gather ``n`` of ``item`` (``blocks`` to break, ``counted`` items that count) with the any-stance loop. Returns the
    count gained (inventory-verified, plus drops counted out of the hotbar's sight until one inventory read)."""
    from . import kit as K

    pol = run.start_progress(n)  # a fresh stop rule per gathered item (craft_kit gathers several); R2 keeps its counters
    assert pol is not None  # collect_loop always runs under a stop rule (start_progress honours the flag)
    st: dict[str, Any] = req.state if req is not None else {}
    opened: set[Cell] = st.setdefault("collect.opened", set())
    targets = _Targets(run, blocks, req.targets if req is not None else [], opened, pol)
    drops = K._drop_tracker(run, counted, req, blocks) if "pending_drops" in run.flags else None
    await K._open_drops(drops, req, item)
    start = await K.count_items(run, counted)
    if req is not None:
        K._resume_counts(req, item, start)
        for c in req.scan_cells():
            targets.add(c)
    if at is not None:
        targets.add(at, front=True)
    got = 0
    legs = int(st.get("gather.legs", 0))
    last: Cell | None = st.get("collect.last")
    stance_fails = 0
    stop: str | None = None
    run.wear_stop = None  # the pickaxe wear floor (rsg.skills.overworld.wear) stops this loop with TOOL_WORN
    for _ in range(4 * run.ocfg.mine_max_blocks_per_call):
        stop = pol.stop(got, now_s=run.now_tick() / 20.0)
        if stop is not None:
            break
        if run.wear_stop:
            stop = "TOOL_WORN"
            break
        nxt = await targets.next(last)
        if nxt is None:
            last = None
            found = await K._sources_near(run, blocks, explored=K._explored(run, legs))
            if source == K.IRON_ORE:
                high = [c for c in found if c.y > run.ff.iron_y_max]
                found = [c for c in found if c.y <= run.ff.iron_y_max]
                if high and not found and got == 0:
                    raise SkillFailure("overworld.iron_above_range", f"iron ore seen only above y {run.ff.iron_y_max} (e.g. {high[0].x},{high[0].y},{high[0].z})", partial=bool(run.evidence))
            fresh = [c for c in found if _t(c) not in opened and not pol.blacklisted(_t(c))]
            if req is not None:
                req.remember_scan([_t(c) for c in fresh], run.now_tick() / 20.0, at=K._feet_at(run))
            for c in fresh:
                targets.add(c, seen_id=source)  # just seen on F3 by this scan: no second probe (the break re-reads the id)
            if fresh:
                continue
            if source == K.STONE:
                dug = await K.dig_for_stone(run, item, n - got, tool, counted)
                got = _gain(drops, await K.count_items(run, counted), start)
                K._gained(run, item, got, drops)
                if run.wear_stop:
                    stop = "TOOL_WORN"  # never an explore leg after it: walking a leg clears blocks with the same pickaxe
                    break
                if dug or got >= n:
                    continue  # dug some (more to dig) or met the count: the stop rule decides next, never an explore leg
            if legs >= run.ocfg.explore_legs:
                stop = "NO_STANCE_IN_REACH" if stance_fails and not got else "NO_TARGET_IN_VIEW"
                break
            legs += 1
            st["gather.legs"] = legs
            if not await K.explore_leg(run, legs, purpose=f"exposed {source.split(':')[-1]}" if source == K.STONE else source.split(":")[-1].replace("_", " ")):
                stop = "NO_STANCE_IN_REACH" if stance_fails and not got else "NO_TARGET_IN_VIEW"
                break
            continue
        cell, bid = nxt
        start_d = K._eye_d(run, cell)
        soft: list[tuple[BlockPos, str]] = []
        why = ""
        ok = False
        used: set[BlockPos] = set()
        for _ in range(run.ocfg.collect_stance_tries):
            # one route: stances in price order until one has the target on the crosshair (a stance whose line of
            # sight runs through a block overhead, which is never broken, gives way to the next)
            stance = await take_stance(run, cell, broke=soft, skip=used, keep=blocks, open_cells=opened)
            if stance is None:
                why = why or "overworld.no_stance"
                break
            used.add(stance.feet)
            cell, bid = await _lowest_in_reach(run, cell, bid, blocks, targets, opened)
            ok = await clear_sightline(run, cell, max_breaks=run.ocfg.collect_soft_breaks, reach=run.ff.block_reach, broke=soft)
            if ok:
                break
            why = "line of sight blocked"
        _soft(pol, soft)
        if not ok:
            if why == "overworld.no_stance":
                stance_fails += 1
            run.note(f"{source.split(':')[-1]} at {cell.x},{cell.y},{cell.z}: {'no stance within reach' if why == 'overworld.no_stance' else why}")
            K._route_end(run, pol, req, cell, start_d, gained=0, broke=False, why=why)
            continue
        lt = run.mc.last
        if lt is None or lt.targeted_block != cell or lt.targeted_block_id not in blocks:
            # on the crosshair now, and not a wanted block (a probe could not see it): not a target, not a route
            run.trace(f"{cell.x},{cell.y},{cell.z} is {getattr(lt, 'targeted_block_id', None)}: not a target")
            continue
        bid = str(lt.targeted_block_id)
        if drops is not None:
            await drops.before_break()
        await _not_straddling(run, cell)
        before = start + got - (drops.unconfirmed if drops is not None else 0)
        if await wear_stop(run, tool, item):
            stop = "TOOL_WORN"
            break
        r = await break_block(run, cell, bid)
        if not r.ok and r.reason in ("motor.refused_overhead", "motor.refused_underfoot") and await K.step_off(run, cell):
            # the walk's momentum left the hitbox straddling the target's column: step aside and break again (a
            # refusal of the motor's safety rule is not a fruitless target)
            r = await break_block(run, cell, bid)
        if not r.ok:
            if r.reason in ("motor.lava_exposed", "core.death", "motor.took_damage") or r.reason in DEADLY_OR_BLIND:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            run.note(f"{source.split(':')[-1]} at {cell.x},{cell.y},{cell.z} not broken ({r.reason})")
            K._route_end(run, pol, req, cell, start_d, gained=0, broke=False, why=r.reason)
            continue
        pol.note_break(wanted=True)
        opened.add(_t(cell))
        last = _t(cell)
        st["collect.last"] = last
        # the column above and below a broken block: known targets, probed when chosen (below only down to the feet
        # level: lower is the ground the player stands on, or a hole)
        _, feet = await run.feet()
        if cell.y - 1 >= math.floor(feet.y + 1e-3):
            targets.add(cell.offset(0, -1, 0))
        targets.add(cell.offset(0, 1, 0))
        if req is not None:
            req.mark([_t(cell.offset(0, -1, 0)), _t(cell.offset(0, 1, 0))], run.now_tick() / 20.0, feet.y)  # R2: seen from here, now
        if drops is not None:
            d = await drops.note_break(cell, before)
            if not drops.can_defer(d, feet):
                await drops.resolve(d)
        else:
            await K.collect_drop(run, cell, counted, before)
        now = await K.count_items(run, counted)
        got = _gain(drops, now, start)
        K._gained(run, item, got, drops)
        if req is not None:
            req.counts = {item: now}
        K._route_end(run, pol, req, cell, start_d, gained=max(0, start + got - before), broke=True)
    if drops is not None:
        await drops.resolve_all()
        await drops.confirm_unconfirmed()
        got = drops.gain(await K.count_items(run, counted), start)
        K._gained(run, item, got, drops)
    unconf = drops.unconfirmed if drops is not None else 0
    run.gather_unconfirmed = unconf  # R5: the gain no inventory read confirmed (_gather never succeeds on it)
    if run.receipt is not None:
        code = K.loop_end_code(got, n, unconf, stop)
        if code is None and drops is not None and drops.n["abandoned"]:
            code = "DROP_ABANDONED"
        run.gather_stop = code
    return got


async def _not_straddling(run: FieldRun, cell: BlockPos) -> None:
    """A walk stops within its tolerance (0.3) and the 0.6-wide hitbox can then overlap the target's column, where the
    motor refuses the cell overhead / underfoot: shuffle to the centre of the feet cell first (the motor's ``center``)."""
    from rsg.motor.geometry import overhead_cells, underfoot_cells

    _, feet = await run.feet()
    f = run.mc.facts
    if cell in overhead_cells(feet, f.player_width, f.player_height) or cell in underfoot_cells(feet, f.player_width):
        r = await run.m.move.center()
        run.keep(r)
        if not r.ok and r.reason in DEADLY_OR_BLIND:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))


def _gain(drops: Any, now: int, start: int) -> int:
    """This attempt's gain: the count since its start, plus its own unconfirmed drops (R5, :meth:`DropTracker.gain`)."""
    return drops.gain(now, start) if drops is not None else now - start


def _soft(pol: Any, soft: list[tuple[BlockPos, str]]) -> None:
    """Soft blocks broken on the way or on the line of sight: ordinary breaks, never against the break budget."""
    for _ in soft:
        pol.note_break(wanted=False)
    soft.clear()


__all__ = ["collect_loop"]
