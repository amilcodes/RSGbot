"""GUI primitives: full inventory read, open a block's screen, crafting, smelting, chests.

Container and inventory screens do NOT pause a single-player 1.16.1 world (opening one
replaces the pause screen), so every GUI primitive runs with the world running and resumes
a move-pause-check pause first. Slot ids are the protocol window ids of the 1.16.1 screens
(``motor.gui.slot_layout`` fact); perception (M04) maps them to screen rectangles.

Every result is verified from the screen read after the clicks: the counts of the moved,
crafted or smelted item in the player sections (and container sections) must change as
intended. The recipe book is used first; the manual 2x2 / 3x3 placement from the
``motor.recipe_patterns`` fact is the fallback. An unreadable slot is never counted as empty:
counts are re-read up to ``config.capture_retries`` times, then the primitive fails with
``motor.screen_unreadable``.

**Unreadable player slots do not block crafting or smelting** (live FULL_to_nether F1 / F2,
2026-10-07: one stone variant or one worn pickaxe the icon reader could not name failed
every craft for 190-900 s IGT). ``craft``, ``smelt`` and ``furnace_collect`` re-read a slot
that reads UNKNOWN, then *set it aside*: the slot is named in the result data
(``unknown_slots`` / ``unknown_positions``), every other player slot is counted, and the
primitive proceeds only when its inputs are certainly present in the readable slots. The
result is verified over the slots readable both before and after (an item already in the
set-aside slot can never be counted as made). Transfers between a chest and the player stay
all-or-nothing (``count_in``): a transfer moves the stack whose contents are unknown.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from rsg.core.body import MouseButton
from rsg.core.evidence import EvidenceKind
from rsg.core.items import SlotReading, SlotState, is_sword
from rsg.core.ledger import LedgerDelta
from rsg.core.observation import ScreenState, ScreenType
from rsg.core.units import BlockPos

from ..context import SCREEN, MotorContext, fail
from ..facts import ScreenLayout
from ..result import MotorResult
from ..sense import Snapshot, keep

CONTAINER_SCREENS = frozenset({ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE, ScreenType.FURNACE, ScreenType.CHEST_SMALL, ScreenType.CHEST_LARGE})
CRAFTING_SCREENS = frozenset({ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE})
CHEST_SCREENS = frozenset({ScreenType.CHEST_SMALL, ScreenType.CHEST_LARGE})


def item_key(item: str, variant: str | None) -> str:
    """JSON-friendly key: ``minecraft:potion#fire_resistance``."""
    return item if variant is None else f"{item}#{variant}"


def layout_for(mc: MotorContext, screen: ScreenType) -> ScreenLayout:
    lay = mc.facts.slot_layout(screen.value)
    if lay is None:
        raise fail("motor.slot_layout_unknown", f"no slot layout for {screen.value}")
    return lay


def _matches(s: SlotReading | None, items: Iterable[str], variant: str | None = None, any_variant: bool = False) -> bool:
    if s is None or s.state is not SlotState.STACK or s.stack is None:
        return False
    return s.stack.item in set(items) and (any_variant or s.stack.variant == variant)


def find_slots(screen: ScreenState, ids: Iterable[int], items: Iterable[str], variant: str | None = None, *, any_variant: bool = False) -> list[int]:
    wanted = list(items)
    return [i for i in ids if _matches(screen.slots.get(i), wanted, variant, any_variant)]


def count_in(screen: ScreenState, ids: Iterable[int], item: str, variant: str | None = None, *, any_variant: bool = False) -> int | None:
    """Total of ``item`` in the given slots; ``None`` if any of them is unreadable."""
    total = 0
    for i in ids:
        s = screen.slots.get(i)
        if s is None or s.state is SlotState.UNKNOWN:
            return None
        if _matches(s, (item,), variant, any_variant):
            assert s.stack is not None
            total += s.stack.count
    return total


def unreadable(screen: ScreenState, ids: Iterable[int]) -> list[int]:
    """The slot ids among ``ids`` that read UNKNOWN (or were not read at all)."""
    return [i for i in ids if (s := screen.slots.get(i)) is None or s.state is SlotState.UNKNOWN]


def slot_names(lay: ScreenLayout, positions: Iterable[int]) -> list[str]:
    """Player-slot positions (indices into ``lay.player_ids()``) as ``hotbar[k]`` / ``main[k]``."""
    hot = len(lay.ids("hotbar"))
    return [f"hotbar[{k}]" if k < hot else f"main[{k - hot}]" for k in sorted(positions)]


@dataclass(frozen=True)
class PlayerSlots:
    """The player slots a GUI primitive counts: all of them except the set-aside unreadable ones.

    ``skip`` holds *positions* in ``ScreenLayout.player_ids()`` (hotbar then main inventory), the
    same player slot on every container screen, so a craft that moves from the inventory screen to
    a crafting table (different window ids) keeps setting aside the same slot.
    """

    skip: frozenset[int] = frozenset()

    def ids(self, lay: ScreenLayout) -> list[int]:
        return [i for k, i in enumerate(lay.player_ids()) if k not in self.skip]

    def window_ids(self, lay: ScreenLayout) -> list[int]:
        pids = lay.player_ids()
        return [pids[k] for k in sorted(self.skip) if k < len(pids)]

    def names(self, lay: ScreenLayout) -> list[str]:
        return slot_names(lay, self.skip)

    def data(self, lay: ScreenLayout) -> dict[str, Any]:
        return {"unknown_slots": self.window_ids(lay), "unknown_positions": self.names(lay)} if self.skip else {}

    def note(self, lay: ScreenLayout) -> str:
        if not self.skip:
            return ""
        n = len(lay.player_ids()) - len(self.skip)
        return f"; set aside unreadable {', '.join(self.names(lay))} (window {self.window_ids(lay)}), counted the other {n}"


async def readable_player_slots(mc: MotorContext, kinds: Iterable[ScreenType]) -> tuple[Snapshot, ScreenState, ScreenLayout, PlayerSlots]:
    """A fresh screen read and the player slots to count on it.

    A slot that reads UNKNOWN is re-read up to ``config.capture_retries`` times (a pick-up
    animation, the cursor or a tooltip passing over it); one still unreadable after that is set
    aside and named, never counted as empty.
    """
    kinds = tuple(kinds)
    skip: frozenset[int] = frozenset()
    for _ in range(mc.config.capture_retries + 1):
        s, scr = await screen_snap(mc, kinds)
        lay = layout_for(mc, scr.screen)
        pids = lay.player_ids()
        bad = set(unreadable(scr, pids))
        skip = frozenset(k for k, i in enumerate(pids) if i in bad)
        if not skip:
            break
    return s, scr, lay, PlayerSlots(skip)


def missing_inputs(mc: MotorContext, screen: ScreenState, ids: Iterable[int], recipe: Mapping[str, Any], n: int) -> list[str]:
    """Recipe inputs NOT certainly present in the readable slots ``ids`` for ``n`` results.

    Each ingredient (an item or a ``#tag``) needs its cell count times the number of crafts;
    ingredients whose members overlap are checked together against the union (two refs cannot
    both claim the same planks). Empty list: every input is certainly there.
    """
    rows, _, _ = _recipe_shape(recipe)
    crafts = max(1, math.ceil(n / max(1, int(recipe.get("count", 1)))))
    need: dict[str, int] = {}
    for row in rows:
        for ref in row:
            if ref is not None:
                need[ref] = need.get(ref, 0) + crafts
    groups: list[tuple[set[str], int, list[str]]] = []
    for ref, k in need.items():
        members = set(mc.facts.tag_members(ref)) or {ref}
        merged = (members, k, [ref])
        rest = []
        for g in groups:
            if g[0] & merged[0]:
                merged = (g[0] | merged[0], g[1] + merged[1], g[2] + merged[2])
            else:
                rest.append(g)
        groups = rest + [merged]
    ids = list(ids)
    out = []
    for members, k, refs in groups:
        have = sum(s.stack.count for i in ids if _matches(s := screen.slots.get(i), members, any_variant=True) and s is not None and s.stack is not None)
        if have < k:
            out.append(f"{'+'.join(refs)}: {have} of {k} readable")
    return out


def empty_slots(screen: ScreenState, ids: Iterable[int]) -> list[int]:
    return [i for i in ids if (s := screen.slots.get(i)) is not None and s.state is SlotState.EMPTY]


def cursor_empty(screen: ScreenState) -> bool | None:
    c = screen.cursor
    if c is None:
        return None
    if c.state is SlotState.UNKNOWN:
        return None
    return c.state is SlotState.EMPTY


async def screen_snap(mc: MotorContext, kinds: Iterable[ScreenType] | None = None) -> tuple[Snapshot, ScreenState]:
    s = await mc.snap(SCREEN)
    scr = s.screen
    if scr is None:
        raise fail("motor.screen_unreadable", "screen state unknown")
    if kinds is not None and scr.screen not in set(kinds):
        raise fail("motor.wrong_screen", f"{scr.screen.value} is open")
    return s, scr


async def count_known(
    mc: MotorContext,
    ids: Iterable[int],
    item: str,
    variant: str | None = None,
    *,
    any_variant: bool = False,
    kinds: Iterable[ScreenType] | None = None,
    what: str = "",
) -> tuple[Snapshot, ScreenState, int]:
    """Count ``item`` in ``ids`` from a fresh screen read; unreadable slots are re-read (never
    taken as 0) and still-unreadable slots raise ``motor.screen_unreadable``."""
    ids = list(ids)
    kinds = None if kinds is None else tuple(kinds)
    bad: list[int] = []
    for _ in range(mc.config.capture_retries + 1):
        s, scr = await screen_snap(mc, kinds)
        n = count_in(scr, ids, item, variant, any_variant=any_variant)
        if n is not None:
            return s, scr, n
        bad = unreadable(scr, ids)
    raise fail("motor.screen_unreadable", f"slots {bad} unreadable while counting {item}{' ' + what if what else ''}", data={"unknown_slots": bad})


async def click(mc: MotorContext, slot_id: int, *, right: bool = False, shift: bool = False) -> None:
    await mc.ensure_running()
    mc.check_cancel()
    r = await mc.body.gui_click(slot_id, MouseButton.RIGHT if right else MouseButton.LEFT, shift)
    if not r.ok:
        raise fail("motor.transfer_failed", f"click on slot {slot_id} refused ({r.reason})")


async def open_inventory(mc: MotorContext) -> tuple[Snapshot, ScreenState, bool]:
    """Open the inventory unless a container screen is already open. Returns (snap, screen, opened)."""
    s = await mc.snap()
    scr = s.screen
    if scr is not None and scr.screen in CONTAINER_SCREENS:
        return s, scr, False
    if scr is not None and scr.screen is not ScreenType.IN_GAME:
        raise fail("motor.wrong_screen", f"{scr.screen.value} is open")
    await mc.ensure_running()
    await mc.body.open_inventory()
    for _ in range(mc.config.gui_open_max_ticks):
        s = await mc.snap()
        if s.screen_type is ScreenType.INVENTORY:
            assert s.screen is not None
            return s, s.screen, True
        await mc.wait(1)
    raise fail("motor.screen_not_open", "the inventory screen did not appear")


async def close_screen(mc: MotorContext) -> MotorResult:
    """Close the open screen and verify the game view is back."""
    await mc.ensure_running()
    await mc.body.close_screen()
    for _ in range(mc.config.gui_open_max_ticks):
        s = await mc.snap()
        if s.screen_type is ScreenType.IN_GAME:
            return MotorResult.success([s.screen_evidence("screen closed")])
        await mc.wait(1)
    raise fail("motor.wrong_screen", "a screen is still open")


def player_counts(screen: ScreenState, layout: ScreenLayout, *, include_extra: bool = True) -> tuple[dict[str, int], list[int]]:
    """Counts of everything in the player sections (+ armour, offhand, grid and cursor when
    ``include_extra``), and the list of unreadable slot ids."""
    ids = layout.player_ids()
    if include_extra:
        ids += layout.ids("armor", "offhand", "grid")
    counts: dict[str, int] = {}
    unknown: list[int] = []
    for i in ids:
        s = screen.slots.get(i)
        if s is None or s.state is SlotState.UNKNOWN:
            unknown.append(i)
            continue
        if s.stack is not None:
            k = item_key(s.stack.item, s.stack.variant)
            counts[k] = counts.get(k, 0) + s.stack.count
    if include_extra and screen.cursor is not None and screen.cursor.stack is not None:
        k = item_key(screen.cursor.stack.item, screen.cursor.stack.variant)
        counts[k] = counts.get(k, 0) + screen.cursor.stack.count
    return counts, unknown


# --- inventory read -------------------------------------------------------------------------------------------------


async def read_full_inventory(mc: MotorContext, *, close: bool = True, partial_ok: bool = False) -> MotorResult:
    """Open the inventory, read every player slot, and hand the WorldModel a full read.

    While the screen is open the primitive waits for the next world view, so the WorldModel
    (the ledger's single writer) commits the read from its own perception tick. The result
    carries the counts and INVENTORY_READ evidence; unreadable slots make it fail (a partial
    read cannot establish the inventory) unless ``partial_ok``: then it succeeds with the readable
    slots' counts as lower bounds, ``complete: False`` and the unreadable slot ids (a caller that
    only needs "at least" counts, like the kit planner, need not stop on an unrelated unknown slot).
    """
    s, scr, opened = await open_inventory(mc)
    state = {"closed": False}
    try:
        return await _read_open_inventory(mc, s, scr, opened, close=close, state=state, partial_ok=partial_ok)
    except BaseException:
        # A read we opened must not outlive itself (live C1, 2026-10-07): a commander.reread was
        # cancelled by a supervisor interrupt while this waited for the next view, the inventory stayed
        # open, and every later skill failed perception_unknown behind it until the attempt stalled.
        # Best effort, raw input only (no verify loop): the lease may already be gone.
        if close and opened and not state["closed"]:
            try:
                await asyncio.wait_for(asyncio.shield(mc.body.close_screen()), timeout=1.0)
            except BaseException:  # noqa: BLE001 - the original exception is the one that matters
                pass
        raise


async def _read_open_inventory(mc: MotorContext, s: Snapshot, scr: ScreenState, opened: bool, *, close: bool, state: dict[str, bool], partial_ok: bool = False) -> MotorResult:
    if scr.screen is not ScreenType.INVENTORY:
        raise fail("motor.wrong_screen", f"{scr.screen.value} is open; close it first")
    lay = layout_for(mc, ScreenType.INVENTORY)
    counts, unknown = player_counts(scr, lay)
    worn = []
    for i in lay.ids("armor"):
        sl = scr.slots.get(i)
        if sl is not None and sl.stack is not None:
            worn.append(sl.stack.item)
    try:
        await mc.ctx.views.next_view(mc.ctx.view.seq, timeout_s=1.0)
    except Exception:  # noqa: BLE001 - the commit is the WorldModel's business; the read stands on its own
        pass
    ev = s.screen_evidence(f"inventory screen: {sum(counts.values())} items in {len(counts)} kinds", after=dict(counts), kind=EvidenceKind.INVENTORY_READ)
    if close and opened:
        state["closed"] = True  # set first: a failed verify must not send a second close (Escape in game = pause menu)
        await close_screen(mc)
    if unknown and not partial_ok:
        raise fail("motor.screen_unreadable", f"{len(unknown)} slots unreadable: {', '.join(map(str, unknown))} (inventory screen ids: main 9-35, hotbar 36-44, armour 5-8, offhand 45)", data={"unknown_slots": unknown, "counts": counts})
    extra = {"complete": False, "unknown_slots": unknown} if unknown else {"complete": True}
    detail = f"{len(unknown)} slots unreadable; counts are lower bounds. " if unknown else ""
    return MotorResult.success([ev], detail=detail + slot_map(scr, lay), data={"counts": counts, "worn": worn, "opened": opened, **extra})


def slot_map(screen: ScreenState, layout: ScreenLayout) -> str:
    """Where each stack is, by inventory-screen slot id (main 9-35, hotbar 36-44): ``slots: 9 cobblestone 64, 12
    gold_block 4, 36 iron_pickaxe``. Live 2026-10-16 (barter practice): told only counts, and seeing no frame while
    the inventory is open, Fable spent ~60 decisions moving main slots into the hotbar blind to find its gold."""
    cells: list[str] = []
    for i in layout.player_ids():
        sl = screen.slots.get(i)
        if sl is None or sl.stack is None:
            continue
        name = sl.stack.item.removeprefix("minecraft:")
        cells.append(f"{i} {name}" + (f" {sl.stack.count}" if sl.stack.count > 1 else ""))
    return ("slots (inventory screen ids; hotbar 36-44): " + ", ".join(cells)) if cells else "slots: all empty"


# --- opening block screens --------------------------------------------------------------------------------------------


async def open_block(mc: MotorContext, block: BlockPos, expect: Iterable[ScreenType], *, allow_guarded: bool = False) -> MotorResult:
    """Aim at ``block`` and use it; succeed when one of the ``expect`` screens opens."""
    from rsg.core.units import Dimension

    from .blocks import aim_at_block, guard_use_target

    want = set(expect)
    s, _ = await aim_at_block(mc, block)
    bid = s.targeted_block_id
    if mc.facts.is_piglin_guarded(bid) and s.dimension is not Dimension.OVERWORLD and s.dimension is not Dimension.END and not allow_guarded:
        mc.soft_refusal("motor.refused_guarded_block", f"opening {bid} angers piglins (gate.piglin.no_container_or_gold_near)")
    guard_use_target(mc, s, allow_guarded=allow_guarded)  # a bed or respawn anchor in the wrong dimension explodes
    await mc.ensure_running()
    async with mc.holding(mc.keys.model_copy(update={"sneak": False})):
        await mc.body.use(1)
    for _ in range(mc.config.gui_open_max_ticks):
        s2 = await mc.snap()
        if s2.screen_type in want:
            return MotorResult.success([s2.screen_evidence(f"{s2.screen_type.value} open for {bid}")], data={"screen": s2.screen_type.value, "block_id": bid})
        await mc.wait(1)
    raise fail("motor.screen_not_open", f"using {bid} at {block} opened no {sorted(t.value for t in want)} screen")


# --- crafting ------------------------------------------------------------------------------------------------------------


def _recipe_shape(recipe: Mapping[str, Any]) -> tuple[list[list[str | None]], int, int]:
    """Grid cells (row-major) holding ingredient refs, plus the pattern height and width."""
    if "pattern" in recipe:
        pattern = [str(r) for r in recipe["pattern"]]
        key = {str(k): str(v) for k, v in dict(recipe["key"]).items()}
        rows = [[None if ch == " " else key[ch] for ch in row] for row in pattern]
        width = max(len(r) for r in pattern)
        rows = [r + [None] * (width - len(r)) for r in rows]
        return rows, len(rows), width
    ings = [str(x) for x in recipe["shapeless"]]
    side = 2 if len(ings) <= 4 else 3
    rows = [[None] * side for _ in range(side)]
    for k, ing in enumerate(ings):
        rows[k // side][k % side] = ing
    h = math.ceil(len(ings) / side)
    w = min(len(ings), side)
    return rows[:h], h, w


async def _reread_after_book(mc: MotorContext, item: str, opened: bool, slots: PlayerSlots) -> tuple[Snapshot, ScreenState, ScreenLayout, int, bool]:
    await close_screen(mc)
    s, scr, _ = await open_inventory(mc)
    lay = layout_for(mc, scr.screen)
    s, scr, n = await count_known(mc, slots.ids(lay), item, any_variant=True, kinds=CRAFTING_SCREENS, what="after the recipe book")
    return s, scr, lay, n, True


RECIPE_BOOK_TOGGLE = "inventory.recipe_book_toggle"


async def craft(mc: MotorContext, item: str, n: int = 1, *, use_recipe_book: bool = True, station: BlockPos | None = None) -> MotorResult:
    """Craft at least ``n`` of ``item`` on the open inventory or crafting-table screen.

    Opens the inventory when nothing is open and the recipe fits the 2x2 grid. Tries the
    recipe book first (one action), then places the pattern by hand. Success requires the
    player-section count of ``item`` to rise by at least ``n``. When the recipe book's
    result is not visible on the open screen the primitive closes it and re-reads a fresh
    inventory screen; ``station`` (the crafting table's position) lets the manual fallback
    re-open a 3x3 grid after that.

    A player slot that stays unreadable is set aside (:class:`PlayerSlots`): the craft goes
    ahead only when the recipe's inputs are certainly present in the readable slots, and the
    result is counted over the slots readable before and after (the set-aside slot is named
    in the result data and never counted).
    """
    if is_sword(item):
        mc.soft_refusal("motor.refused_sword", "gate.weapon.no_sword")
    if n < 1:
        raise ValueError("n must be at least 1")
    recipe = mc.facts.recipe(item)
    s = await mc.snap()
    opened = False
    if s.screen_type not in CRAFTING_SCREENS:
        if recipe is not None:
            _, rh, rw = _recipe_shape(recipe)
            if max(rh, rw) > 2:
                raise fail("motor.screen_not_open", f"{item} needs a crafting table; open one first")
        s, _, opened = await open_inventory(mc)
    s, scr, lay, slots = await readable_player_slots(mc, CRAFTING_SCREENS)
    if slots.skip:
        names = ", ".join(slots.names(lay))
        if recipe is None:
            raise fail("motor.screen_unreadable", f"{names} unreadable and no pattern for {item} to prove its inputs present", data=slots.data(lay))
        short = missing_inputs(mc, scr, slots.ids(lay), recipe, n)
        if short:
            raise fail("motor.screen_unreadable", f"{names} unreadable and the readable slots do not certainly hold the inputs for {n} {item} ({'; '.join(short)})", data={**slots.data(lay), "missing": short})
    alts = mc.facts.recipes(item)
    if len(alts) > 1:
        # the recipe whose inputs the slots hold (2026-10-17: gold ingots from mined nuggets, not from a gold block)
        fits = [r for r in alts if not missing_inputs(mc, scr, slots.ids(lay), r, n)]
        if fits:
            recipe = fits[0]
            if max(_recipe_shape(recipe)[1:]) > 2 and scr.screen is not ScreenType.CRAFTING_TABLE:
                raise fail("motor.screen_not_open", f"{item} from these inputs needs a crafting table; open one first")
    before = count_in(scr, slots.ids(lay), item, any_variant=True)
    if before is None:  # pragma: no cover - readable_player_slots set every unknown player slot aside
        raise fail("motor.screen_unreadable", "player slots unreadable before crafting")
    scr0 = scr  # the screen before crafting (the result check compares the inputs on it)
    evidence: list[Any] = []
    made_by = "recipe_book"
    after = before
    if use_recipe_book and mc.body.capabilities.recipe_book:
        await mc.ensure_running()
        if scr.recipe_book_open is False and RECIPE_BOOK_TOGGLE in scr.widgets:
            # the book starts closed on a fresh client; recipe_book_craft refuses a closed book
            # (live run 2026-10-06: every craft fell back to manual placement)
            tr = await mc.body.click_widget(RECIPE_BOOK_TOGGLE)
            if tr.ok:
                s, scr = await screen_snap(mc, CRAFTING_SCREENS)
                lay = layout_for(mc, scr.screen)
        r = await mc.body.recipe_book_craft(item, n)
        s, scr, after, late = await _count_after(mc, slots, lay, item, before, n, recipe, scr0)
        if late:
            slots = PlayerSlots(slots.skip | late)
        if r.ok and after < before + n and scr.screen is ScreenType.INVENTORY:
            # The open screen may not have redrawn the result yet: re-read it from a freshly
            # opened inventory screen (also the station-free way to see the main inventory).
            # Never on a crafting table: closing it loses the 3x3 grid the manual fallback needs
            # (live run 2026-10-06: wooden_pickaxe then failed "needs a 3x3 grid").
            s, scr, lay, after, opened = await _reread_after_book(mc, item, opened, slots)
        if not r.ok:
            after = before
    if after < before + n:
        made_by = "manual"
        if recipe is None:
            raise fail("motor.recipe_unknown", f"no pattern for {item} and the recipe book did not craft it")
        if station is not None and scr.screen is not ScreenType.CRAFTING_TABLE and max(_recipe_shape(recipe)[1:]) > 2:
            await close_screen(mc)
            rr = await open_block(mc, station, (ScreenType.CRAFTING_TABLE,))
            if not rr.ok:
                return rr
            s, scr = await screen_snap(mc, CRAFTING_SCREENS)
            lay = layout_for(mc, scr.screen)
            opened = False
        await _manual_craft(mc, item, n - (after - before), recipe, lay, slots)
        s, scr, after, late = await _count_after(mc, slots, lay, item, before, n, recipe, scr0)
        if late:
            slots = PlayerSlots(slots.skip | late)
    extra = slots.data(lay)
    if after < before + n:
        if opened:
            await close_screen(mc)
        raise fail("motor.craft_failed", f"{item}: {before} -> {after}, wanted +{n}{slots.note(lay)}", data={"before": before, "after": after, **extra})
    evidence.append(s.screen_evidence(f"{item}: {before} -> {after} ({made_by}){slots.note(lay)}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ))
    if opened:
        await close_screen(mc)
    return MotorResult.success(keep(evidence), data={"item": item, "before": before, "after": after, "made_by": made_by, **extra}, deltas=(LedgerDelta(item=item, delta=after - before, reason="motor.craft"),))


async def _count_after(
    mc: MotorContext, slots: PlayerSlots, lay: ScreenLayout, item: str, before: int, n: int, recipe: Mapping[str, Any] | None, scr_before: ScreenState
) -> tuple[Snapshot, ScreenState, int, frozenset[int]]:
    """Count ``item`` after a craft over the player slots readable now (the set-aside ones stay aside; one that turned
    unreadable after the click, e.g. the new result's slot or a hover highlight, is set aside too and returned).

    Verified by the result, never failed on an unrelated unknown slot (safety cuts 2026-10-09): the count over the
    readable slots is a lower bound, so ``after >= before + n`` proves the craft. When it falls short and a slot turned
    unreadable, the recipe's inputs gone from the slots readable both times prove it instead (the result may sit in
    the slot that turned unreadable): ``after`` then reports ``before + n``."""
    late: frozenset[int] = frozenset()
    for _ in range(mc.config.capture_retries + 1):
        s, scr = await screen_snap(mc, CRAFTING_SCREENS)
        pids = lay.player_ids()
        bad = set(unreadable(scr, slots.ids(lay)))
        late = frozenset(k for k, i in enumerate(pids) if i in bad)
        if not late:
            break
    ids = PlayerSlots(slots.skip | late).ids(lay)
    after = count_in(scr, ids, item, any_variant=True)
    if after is None:  # pragma: no cover - every unreadable slot was set aside above
        raise fail("motor.screen_unreadable", f"slots unreadable while counting {item}")
    if late and recipe is not None and after < before + n:
        # the inputs, counted over the slots readable before (the late slot included: it held them, or it is where the
        # result went) and readable now (the late slot as empty), fell by what n results take; the transient unknowns
        # (a hover, a pick-up animation) were re-read away above
        if _inputs_consumed(mc, scr_before, slots.ids(lay), scr, ids, recipe, n):
            after = before + n
    return s, scr, after, late


def _input_counts(mc: MotorContext, screen: ScreenState, ids: list[int], recipe: Mapping[str, Any]) -> dict[str, int]:
    rows, _, _ = _recipe_shape(recipe)
    out: dict[str, int] = {}
    for ref in {ref for row in rows for ref in row if ref is not None}:
        members = set(mc.facts.tag_members(ref)) or {ref}
        out[ref] = sum(st.stack.count for i in ids if _matches(st := screen.slots.get(i), members, any_variant=True) and st is not None and st.stack is not None)
    return out


def _inputs_consumed(mc: MotorContext, before: ScreenState, ids_before: list[int], after: ScreenState, ids: list[int], recipe: Mapping[str, Any], n: int) -> bool:
    """Each recipe input fell (from the slots readable before to the slots readable now) by at least what ``n`` results take."""
    rows, _, _ = _recipe_shape(recipe)
    crafts = max(1, math.ceil(n / max(1, int(recipe.get("count", 1)))))
    need: dict[str, int] = {}
    for row in rows:
        for ref in row:
            if ref is not None:
                need[ref] = need.get(ref, 0) + crafts
    b, a = _input_counts(mc, before, list(ids_before), recipe), _input_counts(mc, after, ids, recipe)
    return bool(need) and all(b.get(ref, 0) - a.get(ref, 0) >= k for ref, k in need.items())


async def _manual_craft(mc: MotorContext, item: str, n: int, recipe: Mapping[str, Any], lay: ScreenLayout, slots: PlayerSlots = PlayerSlots()) -> None:
    """Place the pattern by hand from the readable player slots and take the result ``ceil(n / count)`` times.

    The caller verifies the count; ingredients are only ever taken from slots read as holding them."""
    rows, h, w = _recipe_shape(recipe)
    gw = lay.grid_width or 0
    if h > gw or w > gw:
        raise fail("motor.screen_not_open", f"{item} needs a {max(h, w)}x{max(h, w)} grid; this screen has {gw}x{gw}")
    per = int(recipe.get("count", 1))
    crafts = max(1, math.ceil(n / per))
    out_slot = lay.ids("output")[0]
    for _ in range(crafts):
        for r, row in enumerate(rows):
            for c, ref in enumerate(row):
                if ref is None:
                    continue
                cell = lay.grid_cell(r, c)
                assert cell is not None
                members = mc.facts.tag_members(ref)
                _, scr = await screen_snap(mc, CRAFTING_SCREENS)
                src = find_slots(scr, slots.ids(lay), members, any_variant=True)
                if not src:
                    raise fail("motor.missing_ingredients", f"no {ref} for {item}{slots.note(lay)}")
                await click(mc, src[0])
                await click(mc, cell, right=True)
                await click(mc, src[0])
        _, scr = await screen_snap(mc, CRAFTING_SCREENS)
        res = scr.slots.get(out_slot)
        if res is None or res.stack is None or res.stack.item != item:
            await _clear_grid(mc, lay)
            raise fail("motor.craft_failed", f"the grid shows no {item} result")
        await click(mc, out_slot)
        await _stow_cursor(mc, lay, item, slots)


async def _stow_cursor(mc: MotorContext, lay: ScreenLayout, item: str, slots: PlayerSlots = PlayerSlots()) -> None:
    """Put the cursor stack into the player sections: merge into a same-item stack only when
    the item's stack size (knowledge item facts) leaves room, otherwise an empty slot. With no
    stack-size fact the item is never merged (an identical full stack would not take it)."""
    for _ in range(4):
        _, scr = await screen_snap(mc)
        if cursor_empty(scr) is not False:
            return
        cur = scr.cursor
        assert cur is not None and cur.stack is not None
        cap = mc.facts.stack_size(cur.stack.item)
        ids = slots.ids(lay)
        same = [] if cap is None else [i for i in find_slots(scr, ids, (cur.stack.item,), cur.stack.variant) if (st := scr.slots[i].stack) is not None and st.count + cur.stack.count <= cap]
        target = same[0] if same else (empty_slots(scr, ids) or [None])[0]
        if target is None:
            raise fail("motor.transfer_failed", f"no room for the {cur.stack.item} on the cursor")
        await click(mc, target)
    raise fail("motor.transfer_failed", "the cursor stack could not be stowed")


async def _clear_grid(mc: MotorContext, lay: ScreenLayout) -> None:
    _, scr = await screen_snap(mc)
    for i in lay.ids("grid"):
        sl = scr.slots.get(i)
        if sl is not None and sl.stack is not None:
            await click(mc, i, shift=True)


# --- moving stacks between sections ---------------------------------------------------------------------------------------


async def _move_count(mc: MotorContext, src: int, dest: int, n: int) -> None:
    """Move ``n`` items from slot ``src`` into slot ``dest`` (pick up, right-click n times, put back)."""
    await click(mc, src)
    for _ in range(n):
        await click(mc, dest, right=True)
    await click(mc, src)


async def _transfer(
    mc: MotorContext,
    item: str,
    n: int | None,
    variant: str | None,
    from_ids: list[int],
    to_ids: list[int],
    kinds: Iterable[ScreenType],
    *,
    any_variant: bool = False,
) -> tuple[int, int, int, int, Snapshot]:
    """Move ``n`` (or all) ``item`` from ``from_ids`` to ``to_ids``; returns before/after counts."""
    kinds = tuple(kinds)
    _, _, src_before = await count_known(mc, from_ids, item, variant, any_variant=any_variant, kinds=kinds, what="before the transfer")
    _, _, dst_before = await count_known(mc, to_ids, item, variant, any_variant=any_variant, kinds=kinds, what="before the transfer")
    want = src_before if n is None else n
    if want > src_before:
        raise fail("motor.item_missing", f"only {src_before} {item} available, {want} requested")
    moved = 0
    for _ in range(len(from_ids) + 2):
        if moved >= want:
            break
        _, scr = await screen_snap(mc, kinds)
        slots = find_slots(scr, from_ids, (item,), variant, any_variant=any_variant)
        if not slots:
            break
        sl = slots[0]
        stack = scr.slots[sl].stack
        assert stack is not None
        remaining = want - moved
        if stack.count <= remaining:
            await click(mc, sl, shift=True)
            moved += stack.count
        else:
            room = [i for i in find_slots(scr, to_ids, (item,), variant, any_variant=any_variant)] + empty_slots(scr, to_ids)
            if not room:
                break
            await _move_count(mc, sl, room[0], remaining)
            moved += remaining
    _, _, src_after = await count_known(mc, from_ids, item, variant, any_variant=any_variant, kinds=kinds, what="after the transfer")
    s, _, dst_after = await count_known(mc, to_ids, item, variant, any_variant=any_variant, kinds=kinds, what="after the transfer")
    return src_before, src_after, dst_before, dst_after, s


async def chest_put(mc: MotorContext, item: str, n: int | None = None, *, variant: str | None = None) -> MotorResult:
    """Move ``n`` (default all) of ``item`` from the player into the open chest."""
    s, scr = await screen_snap(mc, CHEST_SCREENS)
    lay = layout_for(mc, scr.screen)
    sb, sa, db, da, s = await _transfer(mc, item, n, variant, lay.player_ids(), lay.ids("container"), CHEST_SCREENS)
    moved = da - db
    want = sb if n is None else n
    if moved <= 0 or sb - sa != moved:
        raise fail("motor.transfer_failed", f"{item}: chest {db}->{da}, player {sb}->{sa}")
    ev = s.screen_evidence(f"chest {item_key(item, variant)}: {db} -> {da}", before=db, after=da, kind=EvidenceKind.SCREEN)
    res = MotorResult.success([ev], data={"moved": moved, "chest_after": da, "player_after": sa}, deltas=(LedgerDelta(item=item, variant=variant, delta=-moved, reason="motor.chest_put"),))
    if moved < want:
        return MotorResult.failure("motor.target_reached_partial", f"moved {moved} of {want}", evidence=[ev], partial=True, data=res.data, deltas=res.deltas)
    return res


async def chest_take(mc: MotorContext, item: str, n: int | None = None, *, variant: str | None = None) -> MotorResult:
    """Move ``n`` (default all) of ``item`` from the open chest into the player inventory."""
    s, scr = await screen_snap(mc, CHEST_SCREENS)
    lay = layout_for(mc, scr.screen)
    sb, sa, db, da, s = await _transfer(mc, item, n, variant, lay.ids("container"), lay.player_ids(), CHEST_SCREENS)
    moved = da - db
    want = sb if n is None else n
    if moved <= 0 or sb - sa != moved:
        raise fail("motor.transfer_failed", f"{item}: player {db}->{da}, chest {sb}->{sa}")
    ev = s.screen_evidence(f"player {item_key(item, variant)}: {db} -> {da}", before=db, after=da, kind=EvidenceKind.INVENTORY_READ)
    res = MotorResult.success([ev], data={"moved": moved, "player_after": da, "chest_after": sa}, deltas=(LedgerDelta(item=item, variant=variant, delta=moved, reason="motor.chest_take"),))
    if moved < want:
        return MotorResult.failure("motor.target_reached_partial", f"moved {moved} of {want}", evidence=[ev], partial=True, data=res.data, deltas=res.deltas)
    return res


# --- smelting ------------------------------------------------------------------------------------------------------------------


async def smelt(
    mc: MotorContext,
    input_item: str,
    n: int,
    fuel_item: str,
    fuel_n: int,
    *,
    output_item: str | None = None,
    wait: bool = True,
    max_wait_ticks: int | None = None,
) -> MotorResult:
    """Load the open furnace (input slot 0, fuel slot 1), wait for the output, take it.

    The wait is the ``smelting.seconds_per_item`` fact times ``n`` plus a margin, polled on
    the output slot. With ``wait=False`` the furnace is loaded and the result reports the
    expected ready tick. Success requires the output to reach the player sections.
    """
    from rsg.core.units import seconds_to_ticks

    FURNACE = (ScreenType.FURNACE,)
    s, scr = await screen_snap(mc, FURNACE)
    lay = layout_for(mc, ScreenType.FURNACE)
    in_slot, fuel_slot, out_slot = lay.ids("input")[0], lay.ids("fuel")[0], lay.ids("output")[0]
    _, scr, lay, slots = await readable_player_slots(mc, FURNACE)  # an unreadable player slot is set aside, not a blocker
    players = slots.ids(lay)
    loaded: dict[str, tuple[int, int]] = {}
    load_snap: Snapshot | None = None
    for item, count, dest in ((fuel_item, fuel_n, fuel_slot), (input_item, n, in_slot)):  # fuel first: it burns once input arrives
        if count <= 0:
            continue
        _, scr, have = await count_known(mc, players, item, any_variant=True, kinds=FURNACE, what="before loading")
        if have < count:
            if slots.skip:
                raise fail("motor.screen_unreadable", f"{count} {item} needed, {have} in the readable slots{slots.note(lay)}", data={**slots.data(lay), "have": have})
            raise fail("motor.item_missing", f"{count} {item} needed, {have} visible")
        _, _, slot_before = await count_known(mc, (dest,), item, any_variant=True, kinds=FURNACE, what="in the furnace slot")
        placed = 0
        for _ in range(len(players)):
            if placed >= count:
                break
            _, scr = await screen_snap(mc, FURNACE)
            src = find_slots(scr, players, (item,), any_variant=True)
            if not src:
                break
            stack = scr.slots[src[0]].stack
            assert stack is not None
            k = min(stack.count, count - placed)
            await _move_count(mc, src[0], dest, k)
            placed += k
        load_snap, scr, got = await count_known(mc, (dest,), item, any_variant=True, kinds=FURNACE, what="in the furnace slot")
        if got < count:
            raise fail("motor.transfer_failed", f"furnace slot {dest} holds {got} {item}, wanted {count}")
        loaded[item] = (slot_before, got)
    if load_snap is None:
        raise fail("motor.transfer_failed", "nothing was loaded (n and fuel_n are both 0)")
    # evidence of the load comes from the read *after* the last slot was filled
    load_ev = load_snap.screen_evidence(
        f"furnace loaded: {n} {input_item}, {fuel_n} {fuel_item}",
        before={item_key(k, None): b for k, (b, _) in loaded.items()},
        after={item_key(k, None): a for k, (_, a) in loaded.items()},
    )
    per_item = seconds_to_ticks(mc.facts.smelt_seconds)
    start_tick = load_snap.tick
    if not wait:
        if load_ev is None:
            raise fail("motor.screen_unreadable", "the furnace read after loading is not usable as evidence")
        return MotorResult.success([load_ev], data={"ready_tick": None if start_tick is None else start_tick + per_item * n, "per_item_ticks": per_item, "loaded_at_tick": start_tick})
    limit = int(max_wait_ticks or per_item * n + per_item)
    out_item = output_item
    waited = 0
    s, scr = await screen_snap(mc, FURNACE)
    while waited < limit:
        await mc.wait(min(per_item, limit - waited))
        waited += min(per_item, limit - waited)
        s, scr = await screen_snap(mc, FURNACE)
        o = scr.slots.get(out_slot)
        if o is not None and o.stack is not None:
            out_item = out_item or o.stack.item
            if o.stack.item == out_item and o.stack.count >= n:
                break
    o = scr.slots.get(out_slot)
    if o is None or o.stack is None:
        raise fail("motor.smelt_failed", f"no output after {waited} ticks", evidence=keep([load_ev]))
    out_item = o.stack.item
    _, _, before = await count_known(mc, players, out_item, any_variant=True, kinds=FURNACE, what="before taking the output")
    await click(mc, out_slot, shift=True)
    s, scr, after = await count_known(mc, players, out_item, any_variant=True, kinds=FURNACE, what="after taking the output")
    if after <= before:
        raise fail("motor.smelt_failed", f"{out_item} did not reach the readable inventory slots{slots.note(lay)}", evidence=keep([load_ev]), data=slots.data(lay))
    ev = s.screen_evidence(f"{out_item}: {before} -> {after} from the furnace{slots.note(lay)}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)
    result = MotorResult.success(
        keep([load_ev, ev]),
        data={"output_item": out_item, "taken": after - before, "waited_ticks": waited, **slots.data(lay)},
        deltas=(LedgerDelta(item=out_item, delta=after - before, reason="motor.smelt"),),
    )
    if after - before < n:
        return MotorResult.failure("motor.target_reached_partial", f"took {after - before} of {n}", evidence=result.evidence, partial=True, data=result.data, deltas=result.deltas)
    return result


async def furnace_collect(mc: MotorContext) -> MotorResult:
    """Take whatever is in the open furnace's output slot."""
    s, scr = await screen_snap(mc, (ScreenType.FURNACE,))
    lay = layout_for(mc, ScreenType.FURNACE)
    out_slot = lay.ids("output")[0]
    o = scr.slots.get(out_slot)
    if o is None or o.stack is None:
        raise fail("motor.smelt_failed", "the output slot is empty")
    item = o.stack.item
    _, _, lay, slots = await readable_player_slots(mc, (ScreenType.FURNACE,))
    _, _, before = await count_known(mc, slots.ids(lay), item, any_variant=True, kinds=(ScreenType.FURNACE,), what="before collecting")
    await click(mc, out_slot, shift=True)
    s, scr, after = await count_known(mc, slots.ids(lay), item, any_variant=True, kinds=(ScreenType.FURNACE,), what="after collecting")
    if after <= before:
        raise fail("motor.transfer_failed", f"{item} stayed in the furnace or reached no readable slot{slots.note(lay)}", data=slots.data(lay))
    return MotorResult.success([s.screen_evidence(f"{item}: {before} -> {after}{slots.note(lay)}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)], data={"item": item, "taken": after - before, **slots.data(lay)}, deltas=(LedgerDelta(item=item, delta=after - before, reason="motor.furnace_collect"),))
