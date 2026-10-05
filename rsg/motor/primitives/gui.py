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
"""

from __future__ import annotations

import math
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
    for _ in range(mc.config.capture_retries + 1):
        s, scr = await screen_snap(mc, kinds)
        n = count_in(scr, ids, item, variant, any_variant=any_variant)
        if n is not None:
            return s, scr, n
    raise fail("motor.screen_unreadable", f"slots unreadable while counting {item}{' ' + what if what else ''}")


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


async def read_full_inventory(mc: MotorContext, *, close: bool = True) -> MotorResult:
    """Open the inventory, read every player slot, and hand the WorldModel a full read.

    While the screen is open the primitive waits for the next world view, so the WorldModel
    (the ledger's single writer) commits the read from its own perception tick. The result
    carries the counts and INVENTORY_READ evidence; unreadable slots make it fail (a partial
    read cannot establish the inventory).
    """
    s, scr, opened = await open_inventory(mc)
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
        await close_screen(mc)
    if unknown:
        raise fail("motor.screen_unreadable", f"{len(unknown)} slots unreadable", data={"unknown_slots": unknown, "counts": counts})
    return MotorResult.success([ev], data={"counts": counts, "worn": worn, "opened": opened})


# --- opening block screens --------------------------------------------------------------------------------------------


async def open_block(mc: MotorContext, block: BlockPos, expect: Iterable[ScreenType], *, allow_guarded: bool = False) -> MotorResult:
    """Aim at ``block`` and use it; succeed when one of the ``expect`` screens opens."""
    from rsg.core.units import Dimension

    from .blocks import aim_at_block, guard_use_target

    want = set(expect)
    s, _ = await aim_at_block(mc, block)
    bid = s.targeted_block_id
    if mc.facts.is_piglin_guarded(bid) and s.dimension is not Dimension.OVERWORLD and s.dimension is not Dimension.END and not allow_guarded:
        raise fail("motor.refused_guarded_block", f"opening {bid} angers piglins (gate.piglin.no_container_or_gold_near)")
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


async def _reread_after_book(mc: MotorContext, item: str, opened: bool) -> tuple[Snapshot, ScreenState, ScreenLayout, int, bool]:
    await close_screen(mc)
    s, scr, _ = await open_inventory(mc)
    lay = layout_for(mc, scr.screen)
    s, scr, n = await count_known(mc, lay.player_ids(), item, any_variant=True, kinds=CRAFTING_SCREENS, what="after the recipe book")
    return s, scr, lay, n, True


async def craft(mc: MotorContext, item: str, n: int = 1, *, use_recipe_book: bool = True, station: BlockPos | None = None) -> MotorResult:
    """Craft at least ``n`` of ``item`` on the open inventory or crafting-table screen.

    Opens the inventory when nothing is open and the recipe fits the 2x2 grid. Tries the
    recipe book first (one action), then places the pattern by hand. Success requires the
    player-section count of ``item`` to rise by at least ``n``. When the recipe book's
    result is not visible on the open screen the primitive closes it and re-reads a fresh
    inventory screen; ``station`` (the crafting table's position) lets the manual fallback
    re-open a 3x3 grid after that.
    """
    if is_sword(item):
        raise fail("motor.refused_sword", "gate.weapon.no_sword")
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
    s, scr = await screen_snap(mc, CRAFTING_SCREENS)
    lay = layout_for(mc, scr.screen)
    before = count_in(scr, lay.player_ids(), item, any_variant=True)
    if before is None:
        raise fail("motor.screen_unreadable", "player slots unreadable before crafting")
    evidence: list[Any] = []
    made_by = "recipe_book"
    after = before
    if use_recipe_book and mc.body.capabilities.recipe_book:
        await mc.ensure_running()
        r = await mc.body.recipe_book_craft(item, n)
        s, scr, after = await count_known(mc, lay.player_ids(), item, any_variant=True, kinds=CRAFTING_SCREENS, what="after the recipe book")
        if r.ok and after < before + n:
            # The open screen may not have redrawn the result yet: re-read it from a freshly
            # opened inventory screen (also the station-free way to see the main inventory).
            s, scr, lay, after, opened = await _reread_after_book(mc, item, opened)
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
        await _manual_craft(mc, item, n - (after - before), recipe, lay)
        s, scr, after = await count_known(mc, lay.player_ids(), item, any_variant=True, kinds=CRAFTING_SCREENS, what="after crafting")
    if after < before + n:
        if opened:
            await close_screen(mc)
        raise fail("motor.craft_failed", f"{item}: {before} -> {after}, wanted +{n}", data={"before": before, "after": after})
    evidence.append(s.screen_evidence(f"{item}: {before} -> {after} ({made_by})", before=before, after=after, kind=EvidenceKind.INVENTORY_READ))
    if opened:
        await close_screen(mc)
    return MotorResult.success(keep(evidence), data={"item": item, "before": before, "after": after, "made_by": made_by}, deltas=(LedgerDelta(item=item, delta=after - before, reason="motor.craft"),))


async def _manual_craft(mc: MotorContext, item: str, n: int, recipe: Mapping[str, Any], lay: ScreenLayout) -> int:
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
                src = find_slots(scr, lay.player_ids(), members, any_variant=True)
                if not src:
                    raise fail("motor.missing_ingredients", f"no {ref} for {item}")
                await click(mc, src[0])
                await click(mc, cell, right=True)
                await click(mc, src[0])
        _, scr = await screen_snap(mc, CRAFTING_SCREENS)
        res = scr.slots.get(out_slot)
        if res is None or res.stack is None or res.stack.item != item:
            await _clear_grid(mc, lay)
            raise fail("motor.craft_failed", f"the grid shows no {item} result")
        await click(mc, out_slot)
        await _stow_cursor(mc, lay, item)
    _, _, n_after = await count_known(mc, lay.player_ids(), item, any_variant=True, kinds=CRAFTING_SCREENS, what="after crafting")
    return n_after


async def _stow_cursor(mc: MotorContext, lay: ScreenLayout, item: str) -> None:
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
        same = [] if cap is None else [i for i in find_slots(scr, lay.player_ids(), (cur.stack.item,), cur.stack.variant) if (st := scr.slots[i].stack) is not None and st.count + cur.stack.count <= cap]
        target = same[0] if same else (empty_slots(scr, lay.player_ids()) or [None])[0]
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
    players = lay.player_ids()
    loaded: dict[str, tuple[int, int]] = {}
    load_snap: Snapshot | None = None
    for item, count, dest in ((fuel_item, fuel_n, fuel_slot), (input_item, n, in_slot)):  # fuel first: it burns once input arrives
        if count <= 0:
            continue
        _, scr, have = await count_known(mc, players, item, any_variant=True, kinds=FURNACE, what="before loading")
        if have < count:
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
        raise fail("motor.smelt_failed", f"{out_item} did not reach the inventory", evidence=keep([load_ev]))
    ev = s.screen_evidence(f"{out_item}: {before} -> {after} from the furnace", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)
    result = MotorResult.success(
        keep([load_ev, ev]),
        data={"output_item": out_item, "taken": after - before, "waited_ticks": waited},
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
    _, _, before = await count_known(mc, lay.player_ids(), item, any_variant=True, kinds=(ScreenType.FURNACE,), what="before collecting")
    await click(mc, out_slot, shift=True)
    s, scr, after = await count_known(mc, lay.player_ids(), item, any_variant=True, kinds=(ScreenType.FURNACE,), what="after collecting")
    if after <= before:
        raise fail("motor.transfer_failed", f"{item} stayed in the furnace")
    return MotorResult.success([s.screen_evidence(f"{item}: {before} -> {after}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)], data={"item": item, "taken": after - before}, deltas=(LedgerDelta(item=item, delta=after - before, reason="motor.furnace_collect"),))
