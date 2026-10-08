"""R5: the pending-drop lifecycle (``commander.pending_drops``; docs/STUDY_EARLY_GAME.md section 7).

After each break the gathering loop records a :class:`PendingDrop` (the broken cell, where its item should land, the
counts before the break, the break tick) and resolves it before the next break:

=============  ==========================================================================================================
anticipated    the item is in the air or settling (``drop_anticipate_ticks``; ``drop_fall_ticks`` more when it falls two
               blocks or more down an opened column); then one count read
settling       stand within pickup range of the landing cell (beside it, on it, round it) and read the count after each
               stand; a drop that may have rolled off an edge is followed down the fall line (lower open neighbours)
confirmed      the count from our perception rose (the HUD hotbar or the verified ledger): ``drops.confirmed`` + 1
unconfirmed    the HUD cannot show the gain (no partial stack of the item and no empty slot on the hotbar): after
               ``drop_unseen_ticks`` in range it counts as picked up, ``confirmed=False`` until ONE inventory-screen read
               (:meth:`DropTracker.confirm_unconfirmed`, at the end of the request) confirms it
abandoned      ``drop_abandon_ticks`` in range without a gain, or a landing cell no stand can bring into pickup range (a
               drop resting on leaves or a log above the head): ``DROP_ABANDONED``, the landing cell blacklisted for drops
=============  ==========================================================================================================

Pixels only: drops are never seen as entities. The landing cell is inferred from the broken cell and the column below it
(cells this request opened, then F3 probes); the confirmation is only the inventory delta from the HUD hotbar or the
verified ledger. Up to ``drop_pending_max`` drops may stay pending while the loop breaks on, and only while every landing
cell is within pickup range of where the player stands (a column dug from one stance); otherwise a drop is resolved
before the next break (:meth:`DropTracker.before_break`). With R2 the tracker's counters, pending drops and opened cells
live in the request (``request.state["drops.*"]``), so a resumed attempt picks up the drops an earlier one left.

**Per attempt.** ``drops.counts`` are the request's totals (the receipt); :attr:`DropTracker.unconfirmed` is THIS
attempt's, because the loop adds it to a gain measured from the attempt's own start count. Drops an earlier attempt
counted unconfirmed (``carried``) were already reported by its receipt, and they are just as invisible to the next
attempt's start count: :meth:`DropTracker.open_attempt` runs the one inventory read before that start count is taken,
and if the read fails they stay out of the attempt's gain (:meth:`DropTracker.gain`) even when a later read reveals them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from rsg.core.items import SlotState
from rsg.core.units import BlockPos, Vec3
from rsg.motor.context import HUD
from rsg.motor.primitives.blocks import CellState
from rsg.skills.survival.base import DEADLY_OR_BLIND, SkillFailure

from .base import FieldRun

Cell = tuple[int, int, int]
STACK_MAX = 64
STAND_POINTS: tuple[tuple[float, float, float], ...] = ((0.0, 0.0, 0.9), (0.0, 0.0, 0.35), (0.9, 0.0, 0.35), (-0.9, 0.0, 0.35), (0.0, 0.9, 0.35), (0.0, -0.9, 0.35))
"""(dx, dz, tolerance) round the landing cell: beside it first (the drop is inside the pickup box from there and the
player does not end up under the rest of a column), then on it, then round it (the same points as ``kit.DROP_STEPS``)."""


def _t(c: BlockPos) -> Cell:
    return (c.x, c.y, c.z)


@dataclass
class PendingDrop:
    cell: Cell  # the broken cell
    land: Cell  # the air cell the item should rest in (the broken cell, or lower down an opened column)
    before: int  # counted items (HUD hotbar / ledger) before the break
    hb_before: int  # counted items on the HUD hotbar before the break
    tick: int  # break tick (IGT)
    fall: int  # blocks the item falls below the broken cell
    support: str | None = None  # the block it rests on, when probed (a drop on leaves usually ends abandoned)
    state: str = "anticipated"  # anticipated | settling | confirmed | unconfirmed | abandoned


@dataclass(frozen=True)
class CountRead:
    total: int  # max(hotbar, ledger) per counted item, summed (kit.count_items)
    hotbar: int  # counted items on the hotbar alone
    visible: bool  # a pickup would show on the HUD (a partial stack of the item, or an empty slot and none in the main inventory)


async def read_counts(run: FieldRun, counted: list[str]) -> CountRead:
    """ONE HUD capture: the counted items as ``kit.count_items`` sums them, the hotbar part, and whether a pickup of one
    of them would be visible on the hotbar at all (Minecraft fills the first partial stack, hotbar first, then the
    first empty slot)."""
    s = await run.snap(HUD)
    total = hb_total = 0
    led_total = 0
    for it in counted:
        hb = s.hotbar_count(it, None)
        led = run.view.inventory.count(it, None)
        if hb is not None or led is not None:
            total += max(hb or 0, led or 0)
        hb_total += hb or 0
        led_total += led or 0
    slots = s.hotbar
    visible = False
    if slots is not None and not any(sl.state is SlotState.UNKNOWN for sl in slots):
        partial = any(sl.stack is not None and sl.stack.item in counted and sl.stack.count < STACK_MAX for sl in slots)
        empty = any(sl.state is SlotState.EMPTY for sl in slots)
        visible = partial or (empty and led_total <= hb_total)
    return CountRead(total, hb_total, visible)


class DropTracker:
    """``run``'s pending drops for one gathering request (R5)."""

    def __init__(self, run: FieldRun, counted: list[str], *, req: Any = None, keep: tuple[str, ...] = ()) -> None:
        self.run = run
        self.counted = list(counted)
        self.keep = tuple(keep) + tuple(counted)  # never broken walking to a drop: the gathered blocks are targets
        st: dict[str, Any] = req.state if req is not None else {}
        self.n: dict[str, int] = st.setdefault("drops.counts", {"confirmed": 0, "abandoned": 0, "unconfirmed": 0})
        self.pending: list[PendingDrop] = st.setdefault("drops.pending", [])
        self.opened: set[Cell] = st.setdefault("drops.opened", set())  # cells this request broke (open now)
        self.black: set[Cell] = st.setdefault("drops.blacklist", set())  # landing cells given up on
        self.st = st  # "drops.base": the counted items before this request's first break
        self.log: list[str] = []
        self.carried = int(self.n["unconfirmed"])  # earlier attempts' unconfirmed drops (their receipts counted them)
        self.revealed = 0  # carried drops a read made visible after this attempt's start count (never this attempt's gain)
        self.last_shown = 0  # what the last successful inventory read confirmed
        self._started = False  # open_attempt ran: the start count has been (or is about to be) read

    @property
    def unconfirmed(self) -> int:
        """THIS attempt's drops counted as picked up that only an inventory read can confirm."""
        return max(0, int(self.n["unconfirmed"]) - self.carried)

    async def open_attempt(self) -> int:
        """Before the attempt reads its start count: a resumed attempt that carries unconfirmed drops runs the one
        inventory read now, so the start count includes them and they are never counted twice. Returns how many of
        them the read showed (0 when there were none or the read failed)."""
        shown = 0
        if self.carried > 0 and await self.confirm_unconfirmed():
            shown = self.last_shown
        self._started = True
        return shown

    def gain(self, now: int, start: int) -> int:
        """This attempt's gain from a count read ``now`` and its start count: plus its own unconfirmed drops, minus the
        carried ones a later read revealed (an earlier attempt's)."""
        return int(now) - int(start) - self.revealed + self.unconfirmed

    # -- a break --------------------------------------------------------------------------------------------------
    async def note_break(self, cell: BlockPos, before: int) -> PendingDrop:
        """The block at ``cell`` was just broken (``before`` counted items before it): a new pending drop, its landing
        cell inferred down the opened column (cells this request broke, then F3 probes). One HUD read first, inside the
        item's pickup delay (10 ticks), gives the hotbar count before the pickup: a gain into the hotbar is seen even
        when the ledger's larger count hides it in ``count_items``."""
        tick = self.run.now_tick()
        r = await read_counts(self.run, self.counted)
        self.opened.add(_t(cell))
        land, fall, support = await self._landing(cell)
        d = PendingDrop(_t(cell), _t(land), max(int(before), r.total), r.hotbar, tick, fall, support)  # the caller's count may predate a deferred pickup
        self.st.setdefault("drops.base", d.before)
        self.pending.append(d)
        return d

    async def _landing(self, cell: BlockPos) -> tuple[BlockPos, int, str | None]:
        c, fall = cell, 0
        for _ in range(self.run.ocfg.drop_fall_probe_max + 1):
            below = c.offset(0, -1, 0)
            if _t(below) in self.opened:
                c, fall = below, fall + 1
                continue
            if fall >= self.run.ocfg.drop_fall_probe_max:
                break
            p = await self.run.m.blocks.probe(below)
            if p.state in (CellState.EMPTY, CellState.FLUID):
                c, fall = below, fall + 1
                continue
            return c, fall, (p.block_id if p.state is CellState.SOLID else None)
        return c, fall, None

    # -- resolution ---------------------------------------------------------------------------------------------
    def _settle_counts(self, r: CountRead) -> None:
        """Confirm pending drops in break order from a count read (one item per broken block)."""
        live = [d for d in self.pending if d.state in ("anticipated", "settling")]
        if not live:
            return
        first = live[0]
        n = max(r.total - first.before, r.hotbar - first.hb_before, 0)
        for d in live[:n]:
            self._confirm(d)

    def _confirm(self, d: PendingDrop) -> None:
        d.state = "confirmed"
        self.n["confirmed"] += 1
        self._drop(d)

    def _drop(self, d: PendingDrop) -> None:
        if d in self.pending:
            self.pending.remove(d)

    def _in_range(self, feet: Vec3, land: Cell) -> bool:
        o = self.run.ocfg
        h = math.hypot(feet.x - (land[0] + 0.5), feet.z - (land[2] + 0.5))
        return h <= o.drop_pickup_h_b and land[1] - feet.y <= o.drop_pickup_up_b and feet.y - land[1] <= o.drop_pickup_down_b

    def _reachable(self, land: Cell, feet: Vec3) -> bool:
        """Can a stand at the player's ground level, or one block up (a step, a bank), bring the landing cell into
        range? A drop resting higher (on leaves or a log above the head) cannot be picked up by standing anywhere."""
        return land[1] - math.floor(feet.y + 1e-3) <= self.run.ocfg.drop_pickup_up_b + 1.0

    async def before_break(self) -> None:
        """The loop is about to break again: pending drops may stay only up to ``drop_pending_max`` and only while each
        landing cell is within pickup range of where the player stands; otherwise they are resolved now."""
        if not self.pending:
            return
        r = await read_counts(self.run, self.counted)
        self._settle_counts(r)
        live = [d for d in self.pending if d.state in ("anticipated", "settling")]
        if not live:
            return
        _, feet = await self.run.feet()
        if len(live) >= self.run.ocfg.drop_pending_max or not all(self._in_range(feet, d.land) for d in live):
            await self.resolve_all()

    def can_defer(self, d: PendingDrop, feet: Vec3) -> bool:
        live = [x for x in self.pending if x.state in ("anticipated", "settling")]
        return len(live) < self.run.ocfg.drop_pending_max and self._in_range(feet, d.land)

    async def resolve_all(self) -> None:
        for d in list(self.pending):
            await self.resolve(d)

    async def resolve(self, d: PendingDrop) -> str:
        """Run ``d`` through its lifecycle until it is confirmed, unconfirmed or abandoned. Returns the final state."""
        run, o = self.run, self.run.ocfg
        if d.state not in ("anticipated", "settling"):
            return d.state
        wait = o.drop_anticipate_ticks + (o.drop_fall_ticks if d.fall >= 2 else 0) - (run.now_tick() - d.tick)
        if wait > 0:
            await run.mc.wait(wait)
        r = await read_counts(run, self.counted)
        self._settle_counts(r)
        if d.state == "confirmed":
            return d.state
        d.state = "settling"
        _, feet = await run.feet()
        if d.land in self.black or not self._reachable(d.land, feet):
            return self._abandon(d, f"resting on {(d.support or 'something').split(':')[-1]} at y {d.land[1]}, out of pickup reach from the ground")
        stood = 0  # ticks standing within pickup range of the landing cell (the abandon / unseen windows)
        spots = [(d.land, dx, dz, tol, True) for dx, dz, tol in self._stand_points(d.land, feet)]
        rolled = False
        while spots:
            land, dx, dz, tol, at_land = spots.pop(0)
            if at_land and stood >= o.drop_abandon_ticks:
                continue
            _, feet = await run.feet()
            goal = Vec3(land[0] + 0.5 + dx, feet.y, land[2] + 0.5 + dz)
            first = at_land and stood == 0 and not any(sp[4] is False for sp in spots) and len(spots) == len(STAND_POINTS) - 1
            if not ((tol > 0.5 and feet.horizontal_distance(goal) <= tol) or (first and self._in_range(feet, land))):
                await self._walk(goal, tol)  # (already within pickup range of the landing cell: the first stand is here)
            await run.mc.wait(o.drop_step_ticks)
            _, feet = await run.feet()
            if at_land and self._in_range(feet, land):
                stood += o.drop_step_ticks
            r = await read_counts(run, self.counted)
            self._settle_counts(r)
            if d.state == "confirmed":
                return d.state
            if not r.visible and at_land and stood >= o.drop_unseen_ticks:
                d.state = "unconfirmed"
                self.n["unconfirmed"] += 1
                self._drop(d)
                self._note(f"drop of {d.cell[0]},{d.cell[1]},{d.cell[2]} picked up out of the hotbar's sight (unconfirmed until an inventory read)")
                return d.state
            if not spots and not rolled:
                rolled = True  # nothing round the landing cell: follow the fall line (one wait at each lower cell)
                chain = await self._downhill(d.land)
                prev = d.land
                for c in chain:
                    # aim 0.35 past the centre along the fall line: a stop within the tolerance then stands on that
                    # step, not on the edge of the step above (a tighter tolerance sneaks, and sneaking never steps down)
                    sx, sz = c[0] - prev[0], c[2] - prev[2]
                    spots.append((c, 0.35 * sx, 0.35 * sz, 0.35, False))
                    prev = c
        return self._abandon(d, f"no gain after {stood} ticks in pickup range")

    @staticmethod
    def _stand_points(land: Cell, feet: Vec3) -> list[tuple[float, float, float]]:
        """The stand points round the landing cell, from the player's side first: beside it on the line from the player
        (the drop is in the pickup box from there, and that side was just walked), then the cardinal points nearest
        first, then onto the cell (often under the rest of a column, which the walk cannot enter)."""
        cx, cz = land[0] + 0.5, land[2] + 0.5
        vx, vz = feet.x - cx, feet.z - cz
        n = math.hypot(vx, vz)
        first = [(0.0, 0.0, 0.9)] if n < 1e-6 else [(vx / n * 0.9, vz / n * 0.9, 0.35)]
        ring = sorted(((dx, dz, tol) for dx, dz, tol in STAND_POINTS if (dx, dz) != (0.0, 0.0)), key=lambda t: math.hypot(cx + t[0] - feet.x, cz + t[1] - feet.z))
        return first + ring + [(0.0, 0.0, 0.35)]

    async def _walk(self, goal: Vec3, tol: float) -> None:
        """Walk to a stand point, breaking soft blocks in the way (leaves at head height under a canopy kept the walk
        two blocks short of the drop in the sim); a refused or blocked walk just leaves the player where it stopped."""
        from .common import walk_through

        try:
            await walk_through(self.run, goal, tol=tol, max_breaks=self.run.ocfg.collect_walk_breaks, keep=self.keep)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise

    async def _downhill(self, land: Cell) -> list[Cell]:
        """The fall line from the landing cell (the drop bounced or rolled off an edge): from each cell the lowest open
        cardinal neighbour, followed down to its floor, up to three steps. One F3 probe per neighbour and per level
        down; at most ``drop_roll_probe_max`` probes. Returns the stand cells, highest first."""
        budget = self.run.ocfg.drop_roll_probe_max
        out: list[Cell] = []
        cur = BlockPos(*land)
        dirs = [(1, 0), (-1, 0), (0, 1), (0, -1)]
        for _ in range(3):
            best: BlockPos | None = None
            for dx, dz in dirs:
                if budget <= 0 or (best is not None and best.y < cur.y):
                    break  # the line goes on in the direction it came: the other sides are not probed
                n = cur.offset(dx, 0, dz)
                p = await self.run.m.blocks.probe(n)
                budget -= 1
                if p.state is not CellState.EMPTY:
                    continue
                floor = n
                for _ in range(3):
                    if budget <= 0:
                        break
                    q = await self.run.m.blocks.probe(floor.offset(0, -1, 0))
                    budget -= 1
                    if q.state is not CellState.EMPTY:
                        break
                    floor = floor.offset(0, -1, 0)
                if floor.y < cur.y and _t(floor) not in self.black and (best is None or floor.y < best.y):
                    best = floor
            if best is None:
                break
            step = (best.x - cur.x, best.z - cur.z)
            dirs = [step] + [d for d in dirs if d != step]
            out.append(_t(best))
            cur = best
        return out

    def _abandon(self, d: PendingDrop, why: str) -> str:
        d.state = "abandoned"
        self.n["abandoned"] += 1
        self.black.add(d.land)
        self._drop(d)
        self._note(f"drop of {d.cell[0]},{d.cell[1]},{d.cell[2]} abandoned ({why})")
        return d.state

    def _note(self, text: str) -> None:
        self.log.append(text)
        self.run.trace(text)
        if self.run.receipt is not None:
            self.run.receipt.evidence(text)

    # -- the end of the request ---------------------------------------------------------------------------------
    async def confirm_unconfirmed(self) -> bool:
        """ONE inventory-screen read (legal: what a player does) when drops were counted out of the hotbar's sight.
        True when the read ran (the verified ledger now holds the counts); the unconfirmed drops become confirmed."""
        if self.n["unconfirmed"] <= 0:
            return False
        from rsg.skills.survival.common import read_inventory

        try:
            await read_inventory(self.run)
        except SkillFailure as f:
            if f.reason in DEADLY_OR_BLIND:
                raise
            self._note(f"inventory read failed ({f.reason}): {self.n['unconfirmed']} drops stay unconfirmed")
            return False
        # the read is the truth: the unconfirmed drops it shows become confirmed, the rest were not picked up after all
        r = await read_counts(self.run, self.counted)
        base = self.st.get("drops.base")
        shown = self.n["unconfirmed"] if base is None else max(0, min(self.n["unconfirmed"], r.total - int(base) - self.n["confirmed"]))
        self.n["confirmed"] += shown
        self.n["abandoned"] += self.n["unconfirmed"] - shown
        self.n["unconfirmed"] = 0
        self.last_shown = shown
        if self._started and self.carried:
            self.revealed += min(self.carried, shown)  # now in the count, but an earlier attempt's: not this one's gain
        self.carried = 0
        return True

    def report(self) -> None:
        """The drop counters on the receipt (``drops.confirmed`` / ``drops.abandoned`` / ``drops.unconfirmed``)."""
        b = self.run.receipt
        if b is None:
            return
        for k in ("confirmed", "abandoned", "unconfirmed"):
            if self.n[k] or k == "confirmed":
                b.set(f"drops.{k}", self.n[k], "items", confirmed=k != "unconfirmed")


__all__ = ["CountRead", "DropTracker", "PendingDrop", "read_counts"]
