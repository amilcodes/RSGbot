"""Inventory ledger commits: full vs partial reads, the slot model, pending deltas."""

from rsg.core.events import LedgerCommitted
from rsg.core.items import SlotReading
from rsg.core.ledger import LedgerDelta, PendingStatus
from rsg.core.observation import HudState, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.worldmodel import SCREEN_PLAYER_SLOTS
from rsg.worldmodel.testing import chest_screen, hud, inventory_screen, make_rig, obs

PEARL = "minecraft:ender_pearl"
ROD = "minecraft:blaze_rod"


def _pending(view, pid):
    return next(p for p in view.inventory.pending if p.pending_id == pid)


def _full(rig, tick, contents, **kw):
    return rig.feed(tick, screen=inventory_screen(contents, **kw))


def test_slot_maps_cover_the_1_16_1_menus():
    inv = SCREEN_PLAYER_SLOTS[ScreenType.INVENTORY]
    assert inv[36] == "hotbar.0" and inv[44] == "hotbar.8" and inv[9] == "main.9" and inv[35] == "main.35"
    assert inv[45] == "offhand" and inv[8] == "armor.feet" and inv[5] == "armor.head"
    assert SCREEN_PLAYER_SLOTS[ScreenType.CHEST_SMALL][54] == "hotbar.0"
    assert SCREEN_PLAYER_SLOTS[ScreenType.CHEST_LARGE][81] == "hotbar.0"
    assert SCREEN_PLAYER_SLOTS[ScreenType.CRAFTING_TABLE][37] == "hotbar.0"
    assert SCREEN_PLAYER_SLOTS[ScreenType.FURNACE][30] == "hotbar.0"
    for m in SCREEN_PLAYER_SLOTS.values():
        assert len({v for v in m.values() if v.startswith(("main.", "hotbar."))}) == 36


def test_partial_read_cannot_establish_the_inventory():
    rig = make_rig()
    v = rig.feed(0, hud=hud([("ender_pearl", 5)]))
    assert v.inventory.known is False
    assert v.item_count(PEARL) is None
    v = _full(rig, 1, {"hotbar.0": ("ender_pearl", 5)})
    assert v.inventory.known is True and v.item_count(PEARL) == 5
    assert v.item_count("minecraft:dirt") == 0


def test_full_read_counts_every_player_slot_and_cursor():
    rig = make_rig()
    v = _full(rig, 0, {
        "hotbar.0": ("ender_pearl", 14), "main.9": ("ender_pearl", 16), "armor.feet": ("golden_boots", 1),
        "offhand": ("shield", 1), "main.20": ("potion", 1, "fire_resistance"),
    }, cursor=("ender_pearl", 2))
    assert v.item_count(PEARL) == 32
    assert v.item_count("minecraft:golden_boots") == 1
    assert v.item_count("minecraft:potion", "fire_resistance") == 1
    assert any(isinstance(e, LedgerCommitted) and "full read" in e.detail for e in rig.sink.events)


def test_full_read_refused_with_unknown_slot_or_unread_cursor():
    rig = make_rig()
    v = _full(rig, 0, {"hotbar.0": ("ender_pearl", 3)}, unknown=["main.17"])
    assert v.inventory.known is False
    v = _full(rig, 1, {"hotbar.0": ("ender_pearl", 3)}, cursor="unread")
    assert v.inventory.known is False
    v = _full(rig, 2, {"hotbar.0": ("ender_pearl", 3)})
    assert v.inventory.known is True


def test_full_read_may_leave_a_few_slots_unread_when_configured():
    """Live 2026-10-24: an offhand shield (an entity-model icon without a captured template) kept the inventory unknown
    for every carry-restarted attempt. With full_read_max_unread the read establishes it; the counts are lower bounds."""
    from rsg.worldmodel.config import WorldModelConfig

    rig = make_rig(config=WorldModelConfig(strict=True, full_read_max_unread=2))
    v = _full(rig, 0, {"hotbar.0": ("ender_pearl", 3), "main.9": ("bread", 5)}, unknown=["offhand", "main.17"])
    assert v.inventory.known is True and v.item_count(PEARL) == 3 and v.item_count("minecraft:bread") == 5
    assert any(isinstance(e, LedgerCommitted) and "unread offhand, main.17" in e.detail for e in rig.sink.events)
    v = rig.feed(1, hud=hud([("ender_pearl", 2)]))  # partial reads commit as usual after it
    assert v.item_count(PEARL) == 2
    rig2 = make_rig(config=WorldModelConfig(strict=True, full_read_max_unread=2))
    v = _full(rig2, 0, {"hotbar.0": ("ender_pearl", 3)}, unknown=["offhand", "main.17", "armor.head"])
    assert v.inventory.known is False  # more than allowed
    v = _full(rig2, 1, {"hotbar.0": ("ender_pearl", 3)}, unknown=["craft.1"])
    assert v.inventory.known is False  # a grid slot is never left unread: an item in flight


def test_hotbar_read_commits_totals_including_unseen_main_inventory():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 14), "main.9": ("ender_pearl", 16)})
    v = rig.feed(1, hud=hud([("ender_pearl", 12)]))
    assert v.item_count(PEARL) == 28  # 12 visible + 16 in the main inventory, not 12
    v = rig.feed(2, hud=hud([("ender_pearl", 12)]))
    assert v.item_count(PEARL) == 28


def test_hotbar_unknown_and_low_confidence_slots_are_ignored():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 14), "hotbar.1": ("bread", 5)})
    hb = list(hud([("ender_pearl", 14), ("bread", 5)]).hotbar)
    hb[0] = SlotReading.unknown()
    hb[1] = SlotReading.of("minecraft:bread", 1, confidence=0.2)
    v = rig.feed(1, hud=HudState(hotbar=tuple(hb)))
    assert v.item_count(PEARL) == 14 and v.item_count("minecraft:bread") == 5


def test_pending_delta_resolved_by_matching_hotbar_change():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 12), "main.9": ("ender_pearl", 16)})
    pid = rig.wm.propose_delta(LedgerDelta(item=PEARL, delta=3, reason="barter"), "nether.booth_barter")
    v = rig.feed(1, hud=hud([("ender_pearl", 12)]))
    assert _pending(v, pid).status is PendingStatus.UNVERIFIED
    assert v.inventory.count(PEARL, include_pending=True) == 31
    v = rig.feed(2, hud=hud([("ender_pearl", 15)]))
    assert _pending(v, pid).status is PendingStatus.COMMITTED
    assert v.item_count(PEARL) == 31


def test_consecutive_pending_deltas_resolve_together():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 4)})
    a = rig.wm.propose_delta(LedgerDelta(item=PEARL, delta=2, reason="barter"), "s")
    b = rig.wm.propose_delta(LedgerDelta(item=PEARL, delta=4, reason="barter"), "s")
    rig.feed(1)
    v = rig.feed(2, hud=hud([("ender_pearl", 10)]))
    assert _pending(v, a).status is PendingStatus.COMMITTED and _pending(v, b).status is PendingStatus.COMMITTED


def test_unmatched_change_commits_but_leaves_pending_unverified():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 4)})
    pid = rig.wm.propose_delta(LedgerDelta(item=PEARL, delta=5, reason="barter"), "s")
    rig.feed(1)
    v = rig.feed(2, hud=hud([("ender_pearl", 6)]))
    assert v.item_count(PEARL) == 6  # what was seen
    assert _pending(v, pid).status is PendingStatus.UNVERIFIED


def test_change_seen_before_the_proposal_resolves_it_on_lookback():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 10)})
    rig.feed(1, hud=hud([("ender_pearl", 8)]))  # two thrown, read before the skill reports
    pid = rig.wm.propose_delta(LedgerDelta(item=PEARL, delta=-2, reason="throw"), "s")
    v = rig.feed(2)
    assert _pending(v, pid).status is PendingStatus.COMMITTED
    assert v.item_count(PEARL) == 8


def test_pending_superseded_by_a_full_read():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 10)})
    pid = rig.wm.propose_delta(LedgerDelta(item=ROD, delta=5, reason="spawner"), "nether.spawner_bunker")
    rig.feed(1)
    v = _full(rig, 2, {"hotbar.0": ("ender_pearl", 10), "hotbar.1": ("blaze_rod", 3)})
    assert _pending(v, pid).status is PendingStatus.SUPERSEDED
    assert v.item_count(ROD) == 3


def test_items_in_flight_block_partial_commits_until_the_next_full_read():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 10), "craft.1": ("oak_planks", 4), "hotbar.1": ("bread", 3)},
          cursor=("ender_pearl", 2))
    v = rig.feed(1, hud=hud([("ender_pearl", 12), ("bread", 2)]))
    assert v.item_count(PEARL) == 12  # unchanged: where the cursor stack landed is unknown
    assert v.item_count("minecraft:bread") == 2  # other keys still commit
    v = _full(rig, 2, {"hotbar.0": ("ender_pearl", 12), "hotbar.1": ("bread", 2), "main.9": ("oak_planks", 4)})
    v = rig.feed(3, hud=hud([("ender_pearl", 11), ("bread", 2)]))
    assert v.item_count(PEARL) == 11


def test_chest_screen_player_grid_is_a_partial_read():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 10), "main.9": ("ender_pearl", 6)})
    v = rig.feed(1, screen=chest_screen({0: ("ender_pearl", 6)}, {"hotbar.0": ("ender_pearl", 10)}))
    assert v.item_count(PEARL) == 10  # the 6 from main.9 went into the chest
    # cursor holding a stack: ambiguous, skipped
    v = rig.feed(2, screen=chest_screen({}, {"hotbar.0": ("ender_pearl", 4)}, cursor=("ender_pearl", 6)))
    assert v.item_count(PEARL) == 10


def test_unconfirmed_screen_slots_never_drop_counts():
    rig = make_rig()
    _full(rig, 0, {"main.9": ("cobblestone", 64)})
    st = chest_screen({}, {})
    slots = dict(st.slots)
    for sid in list(slots):
        slots[sid] = SlotReading.unknown()
    v = rig.feed(1, screen=ScreenState(screen=ScreenType.CHEST_SMALL, slots=slots, cursor=SlotReading.empty()))
    assert v.item_count("minecraft:cobblestone") == 64


def test_ruleset_mode_commits_on_pixel_evidence():
    rig = make_rig(mode=RunMode.RULESET_PAUSE)
    v = rig.wm.update(obs(0, provenance=Provenance.PIXEL_GUI, screen=inventory_screen({"hotbar.0": ("ender_pearl", 2)})))
    assert v.inventory.known and v.item_count(PEARL) == 2
    assert all(i.provenance is Provenance.PIXEL_GUI for i in v.inventory.items)


def test_derived_provenance_is_never_evidence_for_a_commit():
    rig = make_rig()
    v = rig.wm.update(obs(0, provenance=Provenance.ASSUMED, screen=inventory_screen({"hotbar.0": ("ender_pearl", 2)})))
    assert v.inventory.known is False
    assert rig.wm.diagnostics()["inventory"]["evidence_refused"] == 1


def test_outcome_deltas_are_proposed_not_committed():
    from rsg.core.evidence import Evidence, EvidenceKind
    from rsg.core.outcome import Outcome, OutcomeStatus
    from rsg.worldmodel.testing import stamp_at

    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("ender_pearl", 1)})
    ev = Evidence(kind=EvidenceKind.SCREEN, provenance=Provenance.SIM, stamp=stamp_at(1), source="t", summary="s")
    out = Outcome(call_id="c1", skill="nether.booth_barter", status=OutcomeStatus.SUCCEEDED, reason="core.ok", evidence=(ev,),
                  ledger_deltas=(LedgerDelta(item=PEARL, delta=4, reason="barter"),))
    ids = rig.wm.ingest_outcome(out)
    v = rig.feed(1)
    assert v.item_count(PEARL) == 1 and _pending(v, ids[0]).status is PendingStatus.UNVERIFIED
    v = rig.feed(2, hud=hud([("ender_pearl", 5)]))
    assert _pending(v, ids[0]).status is PendingStatus.COMMITTED


def test_inventory_screen_held_open_commits_only_changes():
    rig = make_rig()
    for t in range(5):
        _full(rig, t, {"hotbar.0": ("ender_pearl", 3)})
    assert rig.wm.diagnostics()["inventory"]["full_commits"] == 1
    v = _full(rig, 5, {"hotbar.0": ("ender_pearl", 4)})
    assert rig.wm.diagnostics()["inventory"]["full_commits"] == 2 and v.item_count(PEARL) == 4


def _crafting_table(grid, player, result=None):
    """Crafting table screen: ``grid`` maps 1..9 to stacks, ``player`` maps player slots to stacks."""
    from rsg.worldmodel.testing import slot

    slots = {0: slot(result)}
    for i in range(1, 10):
        slots[i] = slot(grid.get(i))
    for sid, pslot in SCREEN_PLAYER_SLOTS[ScreenType.CRAFTING_TABLE].items():
        slots[sid] = slot(player.get(pslot))
    return ScreenState(screen=ScreenType.CRAFTING_TABLE, slots=slots, cursor=slot(None))


def test_items_in_the_crafting_table_grid_are_in_flight_not_gone():
    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("obsidian", 10), "main.9": ("obsidian", 4)})
    # 3 obsidian placed in the 3x3 grid: the visible player grid shows 7 + 4
    v = rig.feed(1, screen=_crafting_table({1: ("obsidian", 3)}, {"hotbar.0": ("obsidian", 7), "main.9": ("obsidian", 4)}))
    assert v.item_count("minecraft:obsidian") == 14  # no decrease committed from the grid move
    # on close the items return to some player slot; the hotbar shows them back
    v = rig.feed(2, screen=ScreenState(screen=ScreenType.IN_GAME), hud=hud([("obsidian", 10)]))
    assert v.item_count("minecraft:obsidian") == 14
    # the next full read re-establishes everything
    v = _full(rig, 3, {"hotbar.0": ("obsidian", 10), "main.9": ("obsidian", 4)})
    assert v.item_count("minecraft:obsidian") == 14


def test_an_unreadable_crafting_grid_blocks_the_partial_read():
    from rsg.core.items import SlotReading as SR

    rig = make_rig()
    _full(rig, 0, {"hotbar.0": ("obsidian", 10)})
    scr = _crafting_table({}, {"hotbar.0": ("obsidian", 5)})
    slots = dict(scr.slots)
    slots[4] = SR.unknown()
    v = rig.feed(1, screen=scr.model_copy(update={"slots": slots}))
    assert v.item_count("minecraft:obsidian") == 10


def test_armor_worn_while_the_screen_is_open_then_kept_until_the_hud_armour_changes():
    from rsg.gates.signals import ArmorWorn, coerce_payload
    from rsg.worldmodel import ARMOR_WORN_EXTRA

    rig = make_rig()
    v = rig.feed(0, screen=inventory_screen({"armor.feet": ("golden_boots", 1)}), hud=hud(armor=1))
    r = v.extras[ARMOR_WORN_EXTRA]
    assert r.provenance is Provenance.SIM and r.value["complete"] is True
    assert coerce_payload(r.value, ArmorWorn) == ArmorWorn(items=("minecraft:golden_boots",), complete=True)
    v = rig.feed(5, screen=ScreenState(screen=ScreenType.IN_GAME), hud=hud(armor=1))
    r = v.extras[ARMOR_WORN_EXTRA]
    assert r.provenance is Provenance.LEDGER and r.stamp.tick == 0 and r.value["items"] == ("minecraft:golden_boots",)
    v = rig.feed(9, hud=hud(armor=0))  # the boots broke (or were removed)
    assert ARMOR_WORN_EXTRA not in v.extras


def test_armor_read_incomplete_and_dropped_on_death():
    from rsg.core.items import SlotReading as SR
    from rsg.core.observation import DeathCause
    from rsg.worldmodel import ARMOR_WORN_EXTRA
    from rsg.worldmodel.testing import f3

    rig = make_rig()
    scr = inventory_screen({"armor.feet": ("golden_boots", 1)})
    slots = dict(scr.slots)
    slots[5] = SR.unknown()
    v = rig.feed(0, screen=scr.model_copy(update={"slots": slots}))
    assert v.extras[ARMOR_WORN_EXTRA].value["complete"] is False
    v = rig.feed(1, screen=ScreenState(screen=ScreenType.IN_GAME), hud=hud(armor=1))
    assert ARMOR_WORN_EXTRA not in v.extras  # an incomplete read is never kept
    rig.feed(2, screen=inventory_screen({"armor.feet": ("golden_boots", 1)}), hud=hud(armor=1))
    v = rig.die(3, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0)))
    assert ARMOR_WORN_EXTRA not in v.extras
