"""Item primitives: select, use, eat, throw. Verified by hotbar and HUD reads.

* :func:`select` puts an item in the hand: a number key when it is in the hotbar, otherwise
  an inventory-screen swap into a hotbar slot first. Success = the HUD shows the selected
  slot holding the item. Swords are refused (``gate.weapon.no_sword``).
* :func:`use` holds the use key; with an expected count change it is verified by the hotbar.
  It fails closed: the hotbar, the selected slot and the F3 targeted block and dimension must
  be readable before use is pressed, and it refuses pearls (``motor.throw`` is the pearl
  path), beds outside the Overworld, lava buckets (the portal skill only), carved pumpkins,
  swords, flammable blocks near lava, and any targeted bed / respawn anchor / guarded
  container that the right-click would use (:func:`~rsg.motor.primitives.blocks.guard_use_target`).
* :func:`eat` picks a safe food through the knowledge module's food table (highest
  saturation that fits, or the reserved golden apple on the emergency path) and eats until
  the HUD hunger reaches the target. Evidence: the hunger rise and the food count drop.
* :func:`throw` throws the held throwable (pearl, eye, snowball, splash potion) and checks
  the count dropped; eye throws also report the new eye-track id. Pearls are refused in the
  End and whenever the dimension is unknown (``gate.end.never_pearl_over_void``).
"""

from __future__ import annotations

import asyncio

from typing import Any

from rsg.core.evidence import EvidenceKind
from rsg.core.items import SlotState, is_bed, is_sword
from rsg.core.ledger import LedgerDelta
from rsg.core.observation import ObsChannel, ScreenType
from rsg.core.units import Dimension

from ..context import F3, HUD, MotorAbort, MotorContext, fail
from ..result import MotorResult
from ..sense import Snapshot, keep
from .blocks import HAZARDS, LAVA_BUCKET, check_flammable_place, guard_use_target
from .gui import click, close_screen, find_slots, layout_for, open_inventory, screen_snap

CARVED_PUMPKIN = "minecraft:carved_pumpkin"
ENDER_PEARL = "minecraft:ender_pearl"
ENDER_EYE = "minecraft:ender_eye"
THROWABLES = frozenset({ENDER_PEARL, ENDER_EYE, "minecraft:snowball", "minecraft:egg", "minecraft:splash_potion"})


def refuse_item(item: str, snap: Snapshot | None = None, mc: MotorContext | None = None, *, allow_end_pearl: bool = False) -> None:
    """Swords are never held (with ``mc``: a soft refusal, a warning under ``MotorConfig.safety`` minimal). With
    ``snap``, a pearl is refused unless the dimension is known and not the End (fail closed: an unreadable F3
    dimension refuses the throw; a hard stop at every safety level)."""
    if is_sword(item):
        if mc is None:
            raise fail("motor.refused_sword", "gate.weapon.no_sword")
        mc.soft_refusal("motor.refused_sword", "gate.weapon.no_sword")
    if item == ENDER_PEARL and snap is not None and (snap.dimension is None or (snap.dimension is Dimension.END and not allow_end_pearl)):
        where = "the End" if snap.dimension is Dimension.END else "an unknown dimension"
        if mc is None:
            raise fail("motor.refused_pearl_in_end", f"pearl in {where} (gate.end.never_pearl_over_void)")
        mc.hard_stop("motor.refused_pearl_in_end", f"pearl in {where} (gate.end.never_pearl_over_void)")


def _held_or_fail(s: Snapshot) -> str | None:
    """The held item id, ``None`` for a verified empty hand; raises when the slot is unreadable."""
    if not s.slot_known():
        raise fail("motor.hud_unreadable", "the hotbar or the selected slot is unreadable; use is not pressed blind")
    held = s.held()
    if held is None or held.state is SlotState.UNKNOWN:
        raise fail("motor.hud_unreadable", "the selected hotbar slot is unreadable")
    if held.state is SlotState.EMPTY or held.stack is None:
        return None
    return held.stack.item


HELD_READS = 3  # reads of the selected slot before a use or throw is refused as unreadable


async def _read_held(mc: MotorContext) -> tuple[Snapshot, str | None]:
    """A HUD + F3 read and the held item (:func:`_held_or_fail`), read again a few ticks later when the selected slot
    is unreadable: right after a hotbar switch the slot is often caught mid-redraw (live 2026-10-23 FULL_rsg_village:
    20 uses refused as 'the selected hotbar slot is unreadable' over 4 hours, most right after 'hotbar slot=N', with
    the slot read fine a moment later)."""
    for k in range(HELD_READS):
        s = await mc.snap(HUD, F3)
        try:
            return s, _held_or_fail(s)
        except MotorAbort:
            if k == HELD_READS - 1:
                raise
            await mc.wait(2)
    raise AssertionError("unreachable")


async def select(mc: MotorContext, item: str, *, variant: str | None = None, any_variant: bool = False, prefer_slot: int | None = None) -> MotorResult:
    """Hold ``item`` in the main hand; verified by the HUD selected slot and its stack.

    A frozen read is used as it is (the TRAINING tick freeze); the hotbar tap, the inventory swap and
    their HUD checks need client ticks, so they run with the world going (:meth:`MotorContext.running_reads`)."""
    refuse_item(item, mc=mc)
    s = await mc.read(HUD)
    if s.hotbar is None or s.selected_slot is None:
        raise fail("motor.hud_unreadable", "hotbar not readable")
    idx = s.hotbar_index_of(item, variant, any_variant=any_variant)
    if idx is None or s.selected_slot != idx:
        async with mc.running_reads():
            if idx is None:
                idx = await _bring_to_hotbar(mc, item, variant, any_variant, prefer_slot)
                s = await mc.snap(HUD)
            if s.selected_slot != idx:
                await mc.ensure_running()
                await mc.body.select_slot(idx)
                s = await mc.snap(HUD)
    held = s.held()
    if s.selected_slot != idx or held is None or held.stack is None or held.stack.item != item or (not any_variant and held.stack.variant != variant):
        raise fail("motor.select_failed", f"hotbar slot {idx} does not show {item}")
    ev = s.hud_evidence(f"holding {held.stack.count}x {item} in hotbar slot {idx}", after=idx, kind=EvidenceKind.INVENTORY_READ)
    return MotorResult.success([ev], data={"slot": idx, "count": held.stack.count})


async def _bring_to_hotbar(mc: MotorContext, item: str, variant: str | None, any_variant: bool, prefer_slot: int | None) -> int:
    s, scr, opened = await open_inventory(mc)
    try:
        if scr.screen is not ScreenType.INVENTORY:
            raise fail("motor.wrong_screen", f"{scr.screen.value} is open")
        lay = layout_for(mc, ScreenType.INVENTORY)
        src = find_slots(scr, lay.ids("main"), (item,), variant, any_variant=any_variant)
        if not src:
            raise fail("motor.item_missing", f"no {item} in the inventory")
        hot = lay.ids("hotbar")
        if prefer_slot is not None:
            index = prefer_slot
        else:
            empties = [k for k, sid in enumerate(hot) if (sl := scr.slots.get(sid)) is not None and sl.state is SlotState.EMPTY]
            index = empties[0] if empties else 8
        dest = lay.hotbar_slot_id(index)
        if dest is None:
            raise fail("motor.no_free_hotbar_slot", f"hotbar index {index}")
        await click(mc, src[0])
        await click(mc, dest)
        _, scr = await screen_snap(mc, (ScreenType.INVENTORY,))
        if scr.cursor is not None and scr.cursor.stack is not None:
            await click(mc, src[0])  # the swapped-out stack goes where the item came from
            _, scr = await screen_snap(mc, (ScreenType.INVENTORY,))
        got = scr.slots.get(dest)
        if got is None or got.stack is None or got.stack.item != item:
            raise fail("motor.select_failed", f"{item} did not land in hotbar slot {index}")
        return index
    finally:
        if opened:
            await close_screen(mc)


async def use(
    mc: MotorContext,
    hold_ticks: int = 1,
    *,
    expect_count_delta: int | None = None,
    allow_bed: bool = False,
    allow_lava: bool = False,
    allow_flammable_near_lava: bool = False,
    allow_guarded: bool = False,
) -> MotorResult:
    """Hold use for ``hold_ticks``. Verified only when ``expect_count_delta`` is given.

    Refusals (whatever the caller asks): unreadable hotbar/slot/F3, a pearl in hand (thrown
    only by :func:`throw`), a carved pumpkin, a sword; a bed unless ``allow_bed`` *and* in
    the Overworld; a lava bucket unless ``allow_lava``; a flammable block near visible lava
    (or with the hazard channel unknown) unless ``allow_flammable_near_lava``; a dangerous
    targeted block (:func:`guard_use_target`).
    """
    s, held = await _read_held(mc)
    if held is not None:
        refuse_item(held, s, mc)
        if held == ENDER_PEARL:
            raise fail("motor.refused_pearl", "pearls are thrown by motor.throw (tagged pearl_throw), never by a generic use")
        if is_bed(held) and not (allow_bed and s.dimension is Dimension.OVERWORLD):
            mc.hard_stop("motor.refused_bed_dimension", "gate.bed.outside_overworld (beds are used only by the bed skills)")
        if held == LAVA_BUCKET and not allow_lava:
            # minimal safety: a hand bucket cast is the model's call (live S2_portal 2026-10-09: water placed first,
            # then three lava pours refused while casting the portal by hand)
            mc.soft_refusal("motor.refused_lava_bucket", "gate.portal.water_before_lava; pouring lava by hand")
        if held == CARVED_PUMPKIN:
            mc.hard_stop("motor.refused_pumpkin", "gate.pumpkin.never_wear")
        if mc.facts.is_flammable(held) and not allow_flammable_near_lava:
            s = await mc.snap(HUD, F3, HAZARDS)
            if s.position is None:
                mc.soft_refusal("motor.hazards_unreadable", f"cannot rule out lava near a flammable {held} (position unknown)")
            else:
                s = await check_flammable_place(mc, s, held)
            if s.hud is None:
                s = await mc.snap(HUD, F3)
    guard_use_target(mc, s, allow_bed=allow_bed, allow_guarded=allow_guarded)
    before = s.hotbar_count(held) if held else None
    await mc.ensure_running()
    await mc.body.use(max(1, int(hold_ticks)))
    s2 = await mc.snap(HUD)
    after = s2.hotbar_count(held) if held else None
    if expect_count_delta is not None and before is not None:
        # a frame read right after the click can still show the hotbar from before it (live S2 062544: two lava scoops
        # that filled read "no lava", both buckets ended full of lava and the contact water could not be scooped):
        # read again before calling it unverified, like a lagging facing (aim_stale_rereads)
        for _ in range(mc.config.aim_stale_rereads):
            if after is not None and after - before == expect_count_delta:
                break
            await asyncio.sleep(mc.config.aim_stale_wait_s)
            s2 = await mc.snap(HUD)
            after = s2.hotbar_count(held) if held else None
    if expect_count_delta is not None and before is not None and after is not None:
        if after - before == expect_count_delta:
            ev = s2.hud_evidence(f"{held}: {before} -> {after}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)
            return MotorResult.success([ev], data={"item": held, "before": before, "after": after})
        raise fail("motor.use_unverified", f"{held}: {before} -> {after}, expected {expect_count_delta:+d}")
    return MotorResult(ok=True, reason="core.ok", detail="use pressed; no verification requested", data={"item": held, "before": before, "after": after})


async def throw(mc: MotorContext, item: str | None = None, *, allow_end: bool = False) -> MotorResult:
    """Throw the held (or given) throwable; verified by the hotbar count (and the eye track). ``allow_end``: a pearl in the
    End whose landing the caller knows is over ground (pearl_in's lob into the pit, pearl_down onto the island below)."""
    if item is not None:
        r = await select(mc, item)
        if not r.ok:
            return r
    s, held = await _read_held(mc)
    if held is None:
        raise fail("motor.item_missing", "nothing in hand to throw")
    refuse_item(held, s, mc, allow_end_pearl=allow_end)
    if held not in THROWABLES:
        raise fail("motor.throw_failed", f"{held} is not throwable")
    before = s.hotbar_count(held)
    eye_before = s.eye.throw_id if s.eye is not None else None
    guard_use_target(mc, s)
    await mc.ensure_running()
    await mc.body.use(1)
    s2 = await mc.snap(HUD)
    after = s2.hotbar_count(held)
    ev = []
    data: dict[str, Any] = {"item": held, "before": before, "after": after}
    if before is not None and after is not None and after == before - 1:
        ev.append(s2.hud_evidence(f"threw {held}: {before} -> {after}", before=before, after=after, kind=EvidenceKind.INVENTORY_READ))
    if held == ENDER_EYE:
        e = s2.eye
        if e is not None and e.throw_id != eye_before:
            data["throw_id"] = e.throw_id
            ev.append(s2.evidence(ObsChannel.EYE_TRACK, EvidenceKind.DETECTION, f"eye throw {e.throw_id} tracked"))
    if not ev and before is not None and after is None:
        # the use went out but the count after could not be read (live 2026-11-07 END-19: a pearl_down mid-fall read
        # "3 -> None" and was reported failed): unverified, not failed; a readable unchanged count still fails
        return MotorResult.success((), detail=f"threw {held}? the count after could not be read ({before} -> ?)", data=data)
    if not ev:
        raise fail("motor.throw_failed", f"{held}: {before} -> {after}")
    return MotorResult.success(keep(ev), data=data, deltas=(LedgerDelta(item=held, delta=-1, reason="motor.throw"),))


def _available_foods(mc: MotorContext, s: Snapshot) -> dict[str, int]:
    from rsg.knowledge.foods import held_counts

    return held_counts(s.hotbar, mc.ctx.view.inventory)[0]


async def eat(mc: MotorContext, *, food: str | None = None, until_hunger: int | None = None, before_fight: bool = False, allow_reserved: bool = False, max_items: int = 8) -> MotorResult:
    """Eat until the HUD hunger reaches ``until_hunger`` (default: full), verified per item.

    Food choice comes from :class:`rsg.knowledge.foods.FoodTable` over the run's facts
    (``NotConfigured`` when the food facts are missing and no ``food`` is given).
    """
    table = None
    if food is None or until_hunger is None:
        from rsg.knowledge.foods import FoodTable

        table = FoodTable.from_facts(mc.ctx.facts)
    target = until_hunger if until_hunger is not None else (table.max_hunger if table is not None else 0)
    s = await mc.snap(HUD)
    hunger = s.hunger
    if hunger is None:
        raise fail("motor.hud_unreadable", "hunger unknown")
    start_hunger = hunger
    if hunger >= target and not (allow_reserved and food is None):
        raise fail("motor.not_hungry", f"hunger {hunger} >= {target}", data={"hunger": hunger})
    eat_ticks = mc.facts.use_ticks("eat")
    evidence = []
    eaten: list[str] = []
    deltas: list[LedgerDelta] = []
    for _ in range(max_items):
        if hunger >= target and not (allow_reserved and not eaten and food is None):
            break
        choice = food
        if choice is None:
            assert table is not None
            choice = table.choose_to_eat(_available_foods(mc, s), hunger, before_fight=before_fight, allow_reserved=allow_reserved)
        if choice is None:
            if eaten:
                break
            raise fail("motor.no_food", "no safe food held")
        if hunger >= target and not (table is not None and table.is_reserved(choice)):
            if eaten:
                break
            raise fail("motor.not_hungry", f"hunger {hunger} >= {target} and no reserved food held", data={"hunger": hunger})
        sel = await select(mc, choice)
        if not sel.ok:
            if eaten:
                break
            return sel
        s = await mc.snap(HUD, F3)
        count_before = s.hotbar_count(choice)
        guard_use_target(mc, s)  # a right-click on a bed / anchor / guarded chest uses the block first
        await mc.ensure_running()
        await mc.body.use(eat_ticks + 2)
        await mc.wait(1)
        s2 = await mc.snap(HUD)
        h2 = s2.hunger
        count_after = s2.hotbar_count(choice)
        rose = h2 is not None and h2 > hunger
        consumed = count_before is not None and count_after is not None and count_after < count_before
        if not rose and not consumed:
            raise fail("motor.eat_failed", f"{choice}: hunger {hunger} -> {h2}", evidence=keep(evidence), partial=bool(eaten))
        evidence.append(s2.hud_evidence(f"ate {choice}: hunger {hunger} -> {h2}, count {count_before} -> {count_after}", before=hunger, after=h2))
        eaten.append(choice)
        deltas.append(LedgerDelta(item=choice, delta=-1, reason="motor.eat"))
        hunger = h2 if h2 is not None else hunger
        s = s2
    return MotorResult.success(keep(evidence), data={"eaten": eaten, "hunger_before": start_hunger, "hunger_after": hunger}, deltas=tuple(deltas))
