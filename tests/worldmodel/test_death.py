"""Death point, cause, dropped items, the debounced death / respawn edges and the two
loaded-time despawn clocks (incl. the Nether freeze)."""

import pytest

from rsg.core.errors import EvidenceRequired
from rsg.core.events import Death, Respawned
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.knowledge import Fact, FactBase, FactStatus
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.observation import DeathCause, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Vec3
from rsg.worldmodel import DEATH_POINT_EXTRA, RECOVERABLE_UNCERTAIN, DeathItemsDespawned, DimensionChanged, WorldModelConfig
from rsg.worldmodel.testing import death, f3, hud, inventory_screen, make_rig, stamp_at

NETHER, OW, END = Dimension.NETHER, Dimension.OVERWORLD, Dimension.END
DEATH_SCREEN = ScreenState(screen=ScreenType.DEATH)
IN_GAME = ScreenState(screen=ScreenType.IN_GAME)
DESPAWN = FactBase.load_core().num("items.despawn_ticks_loaded")


def _dp(view, include_retired=False):
    es = [e for e in view.coords.entries if e.kind is CoordKind.DEATH_POINT and (include_retired or e.status is EntryStatus.ACCEPTED)]
    return es[-1] if es else None


def _extra(view):
    return view.extras[DEATH_POINT_EXTRA].value


# -- death point and the Nether freeze ---------------------------------------------------------------------


def test_death_point_from_last_fix_and_nether_freeze_while_in_overworld():
    rig = make_rig()
    rig.feed(0, f3=f3((10.0, 70.0, 10.0), NETHER), screen=inventory_screen({"hotbar.0": ("ender_pearl", 7)}))
    v = rig.die(100, DeathCause.FALL, f3=f3((10.0, 70.0, 10.0), NETHER))
    e = _dp(v)
    assert e is not None and e.dimension is NETHER and e.pos == Vec3(10.0, 70.0, 10.0)
    assert e.attrs["cause"] == "fall" and e.attrs["items_lost"] is False and e.attrs["recoverable"] is True
    assert e.attrs["despawn_ticks_remaining"] == DESPAWN
    assert e.attrs["items_dropped"] == {"ender_pearl": 7}
    assert e.attrs["position_uncertainty_blocks"] == 0.0
    assert v.inventory.known and v.item_count("minecraft:ender_pearl") == 0  # dropped
    deaths = rig.events(Death)
    assert len(deaths) == 1 and deaths[0].recoverable and deaths[0].dimension == NETHER.value

    rig.feed(110, death=death(DeathCause.FALL))  # still on the death screen: both clocks run
    v = rig.respawn(120, f3=f3((80.0, 64.0, 80.0), OW))  # respawned in the Overworld
    assert len(rig.events(Death)) == 1
    assert len(rig.events(Respawned)) == 1
    assert rig.events(DimensionChanged)[-1].via == "respawn"
    assert not [x for x in v.coords.entries if x.kind in (CoordKind.OW_PORTAL, CoordKind.NETHER_PORTAL)]
    assert _extra(v)["despawn_ticks_remaining"] == DESPAWN - 20

    v = rig.feed(1120, f3=f3((81.0, 64.0, 80.0), OW))  # 1000 ticks in the Overworld: Nether time is frozen
    dp = _extra(v)
    assert dp["despawn_ticks_remaining"] == DESPAWN - 20
    assert dp["clock_running"] is False and dp["clock_certain"] is False
    assert _dp(v).attrs["clock_running"] is False

    rig.feed(1200, screen=ScreenState(screen=ScreenType.LOADING))  # unknown dimension: conservative, runs
    v = rig.feed(1210, f3=f3((10.0, 70.0, 12.0), NETHER))
    assert _extra(v)["despawn_ticks_remaining"] == DESPAWN - 30
    assert _extra(v)["clock_running"] is True and _extra(v)["clock_certain"] is True  # back beside the items

    remaining = int(DESPAWN - 30)
    v = rig.feed(1210 + remaining - 1, f3=f3((10.0, 70.0, 12.0), NETHER))
    assert _dp(v) is not None and _extra(v)["despawn_ticks_remaining"] == 1
    # The pessimistic clock expires first (it counted the loading-screen ticks): flagged, not retired.
    v = rig.feed(1210 + remaining, f3=f3((10.0, 70.0, 12.0), NETHER))
    e = _dp(v)
    assert e is not None and e.attrs["possibly_despawned"] is True and e.attrs["recoverable"] == RECOVERABLE_UNCERTAIN
    assert _extra(v)["despawn_ticks_remaining_optimistic"] == 10
    assert rig.events(DeathItemsDespawned) == []
    # The certain clock (death screen + time beside the point) expires 10 ticks later.
    v = rig.feed(1210 + remaining + 10, f3=f3((10.0, 70.0, 12.0), NETHER))
    assert _dp(v) is None  # retired
    retired = _dp(v, include_retired=True)
    assert retired.status is EntryStatus.RETIRED and retired.attrs["despawned"] is True
    assert len(rig.events(DeathItemsDespawned)) == 1
    assert _extra(v)["recoverable"] is False


def test_overworld_death_clock_keeps_running_in_the_nether_conservatively():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    rig.die(10, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), OW))
    rig.respawn(20, f3=f3((5.0, 64.0, 5.0), NETHER))
    v = rig.feed(1020, f3=f3((5.0, 64.0, 5.0), NETHER))
    assert _extra(v)["despawn_ticks_remaining"] == DESPAWN - 1010
    assert _extra(v)["clock_running"] is True
    assert _extra(v)["despawn_ticks_remaining_optimistic"] == DESPAWN - 10  # only the death-screen time is certain


def test_end_death_items_are_not_declared_despawned_while_the_player_is_in_the_overworld():
    rig = make_rig()
    rig.feed(0, f3=f3((40.0, 60.0, 0.0), END))
    rig.die(10, DeathCause.MOB, f3=f3((40.0, 60.0, 0.0), END))
    rig.respawn(20, f3=f3((100.0, 64.0, 100.0), OW))
    tick = 20
    while tick < 20 + DESPAWN + 1000:  # re-gearing in the Overworld for over five minutes
        tick += 200
        v = rig.feed(tick, f3=f3((100.0, 64.0, 100.0), OW))
    e = _dp(v)
    assert e is not None and e.status is EntryStatus.ACCEPTED  # the re-entry target is kept
    assert e.attrs["possibly_despawned"] is True and e.attrs["recoverable"] == RECOVERABLE_UNCERTAIN
    assert _extra(v)["despawn_ticks_remaining"] == 0
    assert _extra(v)["despawn_ticks_remaining_optimistic"] == DESPAWN - 10
    assert rig.events(DeathItemsDespawned) == []


def test_same_dimension_death_nearby_is_retired_when_surely_despawned():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    rig.die(10, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), OW))
    rig.respawn(20, f3=f3((6.0, 64.0, 0.0), OW))  # bed beside the death point
    v = rig.feed(10 + int(DESPAWN), f3=f3((6.0, 64.0, 0.0), OW))
    assert _dp(v) is None
    assert len(rig.events(DeathItemsDespawned)) == 1


def test_nether_freeze_needs_a_recent_f3_dimension():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), NETHER))
    rig.die(10, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), NETHER))
    rig.respawn(20, f3=f3((9.0, 64.0, 9.0), OW))
    v = rig.feed(30, f3=f3((9.0, 64.0, 9.0), OW))
    assert _extra(v)["clock_running"] is False and _extra(v)["despawn_ticks_remaining"] == DESPAWN - 10
    # F3 becomes unreadable (GUI open, overlay occluded); a one-frame portal loading screen may be missed
    v = rig.feed(100, screen=inventory_screen({}))
    assert _extra(v)["clock_running"] is True  # last F3 dimension is 70 ticks old: freeze not trusted
    assert v.dimension.status.value == "stale"
    v = rig.feed(600, screen=inventory_screen({}))
    assert _extra(v)["despawn_ticks_remaining"] == DESPAWN - 10 - 500


# -- cause and position -------------------------------------------------------------------------------------


@pytest.mark.parametrize("cause,dim", [(DeathCause.LAVA, NETHER), (DeathCause.VOID, END)])
def test_lava_and_void_deaths_lose_the_items(cause, dim):
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 40.0, 0.0), dim))
    v = rig.die(5, cause, f3=f3((0.0, 30.0, 0.0), dim))
    e = _dp(v)
    assert e.attrs["items_lost"] is True and e.attrs["recoverable"] is False
    assert e.attrs["despawn_ticks_remaining"] is None and e.attrs["despawn_deadline_tick"] is None
    assert rig.events(Death)[-1].recoverable is False
    v = rig.feed(9000, death=death(cause))
    assert _dp(v) is not None  # kept as a record (no timer), still marked unrecoverable


def test_unknown_cause_after_lava_overlay_is_inferred_as_lava():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 40.0, 0.0), NETHER), hud=hud(in_lava=True))
    v = rig.die(20, None, f3=f3((0.0, 40.0, 0.0), NETHER))
    e = _dp(v)
    assert e.attrs["cause"] == "lava" and e.attrs["cause_inferred"] is True and e.attrs["items_lost"] is True


def test_unknown_cause_without_lava_stays_unknown():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 40.0, 0.0), NETHER), hud=hud(in_lava=False))
    v = rig.die(20, None, f3=f3((0.0, 40.0, 0.0), NETHER))
    assert _dp(v).attrs["cause"] == "unknown" and _dp(v).attrs["items_lost"] is False


def test_death_without_a_recent_fix_records_no_position():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    v = rig.die(700, DeathCause.MOB)
    assert _dp(v) is None
    ev = rig.events(Death)[-1]
    assert ev.position is None and ev.recoverable is False
    assert _extra(v)["xyz"] is None and _extra(v)["recoverable"] is False


def test_death_from_an_older_fix_carries_its_uncertainty():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    v = rig.die(80, DeathCause.MOB)  # fix 80 ticks old: the player may have moved since
    e = _dp(v)
    assert e.attrs["position_basis"] == "last_fix" and e.pos == Vec3(0.0, 64.0, 0.0)
    assert e.attrs["position_uncertainty_blocks"] > 10.0
    assert e.confidence < 0.5
    assert _extra(v)["position_uncertainty_blocks"] == e.attrs["position_uncertainty_blocks"]


def test_death_from_dead_reckoned_position_is_marked():
    rig = make_rig(config=WorldModelConfig(strict=True, death_fix_max_age_ticks=20))
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    v = rig.die(40, DeathCause.MOB)  # fix too old for "last_fix", within the recording bound
    e = _dp(v)
    assert e.attrs["position_basis"] == "dead_reckoned" and e.provenance is Provenance.DEAD_RECKONED
    assert e.confidence < 1.0
    assert e.attrs["position_uncertainty_blocks"] == pytest.approx(20.0, abs=0.01)


# -- debounced edges ------------------------------------------------------------------------------------------


def test_death_screen_only_signal_and_single_edge():
    rig = make_rig()
    rig.feed(0, f3=f3((1.0, 64.0, 1.0), OW))
    rig.feed(2, screen=DEATH_SCREEN)
    assert rig.events(Death) == []  # one frame is not a death yet
    v = rig.feed(3, screen=DEATH_SCREEN)
    rig.feed(4, screen=DEATH_SCREEN)
    assert len(rig.events(Death)) == 1
    assert _dp(v).attrs["cause"] == "unknown"
    rig.feed(5, screen=IN_GAME, f3=f3((50.0, 64.0, 50.0), OW))
    assert rig.events(Respawned) == []  # one alive frame is not a respawn yet
    rig.feed(6, screen=IN_GAME, f3=f3((50.0, 64.0, 50.0), OW))
    assert len(rig.events(Respawned)) == 1


def test_an_unknown_frame_during_the_death_fade_is_not_a_respawn():
    rig = make_rig()
    rig.feed(0, f3=f3((1.0, 64.0, 1.0), OW), screen=inventory_screen({"hotbar.0": ("ender_pearl", 9)}))
    rig.feed(1, screen=DEATH_SCREEN)
    rig.feed(2, screen=DEATH_SCREEN)
    for t, scr in ((3, ScreenType.UNKNOWN), (4, ScreenType.DEATH), (5, ScreenType.LOADING), (6, ScreenType.DEATH)):
        rig.feed(t, screen=ScreenState(screen=scr), hud=hud())
    v = rig.feed(7, screen=DEATH_SCREEN)
    assert len(rig.events(Death)) == 1 and rig.events(Respawned) == []
    dps = [e for e in v.coords.entries if e.kind is CoordKind.DEATH_POINT]
    assert len(dps) == 1 and dps[0].attrs["items_dropped"] == {"ender_pearl": 9}
    assert _extra(v)["entry_id"] == dps[0].entry_id


def test_a_single_misclassified_death_frame_changes_nothing():
    rig = make_rig()
    rig.feed(0, f3=f3((1.0, 64.0, 1.0), OW), screen=inventory_screen({"hotbar.0": ("ender_pearl", 7), "main.9": ("ender_pearl", 16)}))
    rig.feed(1, f3=f3((1.0, 64.0, 1.0), OW), screen=DEATH_SCREEN)
    v = rig.feed(2, f3=f3((1.0, 64.0, 1.0), OW), screen=IN_GAME, hud=hud([("ender_pearl", 7)]))
    assert rig.events(Death) == []
    assert v.item_count("minecraft:ender_pearl") == 23  # the slot model was not emptied
    v = rig.feed(3, f3=f3((1.0, 64.0, 1.0), OW), screen=IN_GAME, hud=hud([("ender_pearl", 6)]))
    assert v.item_count("minecraft:ender_pearl") == 22
    assert rig.wm.diagnostics()["stats"]["death_edges_unconfirmed"] == 1


def test_a_spurious_respawn_does_not_create_a_second_death():
    rig = make_rig()
    rig.feed(0, f3=f3((1.0, 64.0, 1.0), OW))
    rig.die(1, DeathCause.FALL)
    # two misclassified game-screen frames with a HUD read (no F3): a respawn is confirmed...
    rig.feed(2, screen=IN_GAME, hud=hud())
    rig.feed(3, screen=IN_GAME, hud=hud())
    # ...but the death screen is back and no fix ever placed the player elsewhere
    v = rig.feed(4, screen=DEATH_SCREEN)
    v = rig.feed(5, screen=DEATH_SCREEN)
    assert len(rig.events(Death)) == 1
    assert len([e for e in v.coords.entries if e.kind is CoordKind.DEATH_POINT]) == 1
    assert rig.wm.diagnostics()["stats"]["death_edges_rearmed"] == 1
    assert rig.wm.diagnostics()["dead"] is True


def test_a_real_second_death_after_moving_away_is_recorded():
    rig = make_rig()
    rig.feed(0, f3=f3((1.0, 64.0, 1.0), OW))
    rig.die(1, DeathCause.FALL, f3=f3((1.0, 64.0, 1.0), OW))
    rig.respawn(2, f3=f3((30.0, 64.0, 30.0), OW))
    rig.die(50, DeathCause.MOB, f3=f3((31.0, 64.0, 30.0), OW))
    assert len(rig.events(Death)) == 2


def test_missed_respawn_is_detected_from_far_fixes():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    rig.die(5, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), OW))
    rig.feed(30, f3=f3((300.0, 70.0, -20.0), OW))  # death channel gone, player far away
    assert rig.events(Respawned) == []
    v = rig.feed(31, f3=f3((300.1, 70.0, -20.0), OW))
    assert len(rig.events(Respawned)) == 1
    assert v.position.status.value == "ok" and v.position.value.x == 300.1


def test_inventory_reads_are_ignored_while_dead_or_dying():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW), screen=inventory_screen({"hotbar.0": ("bread", 4)}))
    rig.feed(1, f3=f3((0.0, 64.0, 0.0), OW), death=death(DeathCause.MOB), hud=hud([("bread", 2)]))  # pending
    assert rig.wm.latest().item_count("minecraft:bread") == 4
    rig.feed(1, f3=f3((0.0, 64.0, 0.0), OW), death=death(DeathCause.MOB))
    v = rig.feed(2, death=death(DeathCause.MOB), hud=hud([("bread", 4)]))
    assert v.item_count("minecraft:bread") == 0


# -- recovery and facts ---------------------------------------------------------------------------------------


def test_mark_recovered_needs_evidence():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    v = rig.die(1, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), OW))
    eid = _dp(v).entry_id
    with pytest.raises(EvidenceRequired):
        rig.wm.mark_death_point_recovered(eid, [])
    derived = Evidence(kind=EvidenceKind.READING, provenance=Provenance.DEAD_RECKONED, stamp=stamp_at(2), source="t", summary="x")
    with pytest.raises(EvidenceRequired):
        rig.wm.mark_death_point_recovered(eid, [derived])
    ev = Evidence(kind=EvidenceKind.INVENTORY_READ, provenance=Provenance.SIM, stamp=stamp_at(2), source="t", summary="picked up")
    rig.wm.mark_death_point_recovered(eid, [ev])
    v = rig.wm.refresh()
    assert _dp(v) is None
    assert _dp(v, include_retired=True).attrs["recovered"] is True


def test_missing_despawn_fact_leaves_the_deadline_unknown():
    speed = Fact(id="boat.water_speed", title="t", value=8, version="1.16.1", source_url="https://example.org/x", status=FactStatus.CITED)
    rig = make_rig(facts=FactBase([speed]))
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    v = rig.die(1, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), OW))
    e = _dp(v)
    assert e.attrs["despawn_deadline_tick"] is None and e.attrs["despawn_ticks_remaining"] is None
    assert "items.despawn_ticks_loaded" in e.attrs["despawn_unknown_reason"]
    assert rig.wm.diagnostics()["despawn_problem"]
    v = rig.feed(100000, f3=f3((0.0, 64.0, 0.0), OW))
    assert _dp(v) is not None and _dp(v).attrs["possibly_despawned"] is False  # never guessed


def test_without_the_freeze_fact_the_nether_clock_runs():
    core = FactBase.load_core()
    facts = FactBase([core.get(i) for i in core.ids() if i != "nether.frozen_while_player_in_overworld"])
    rig = make_rig(facts=facts)
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), NETHER))
    rig.die(1, DeathCause.MOB, f3=f3((0.0, 64.0, 0.0), NETHER))
    rig.respawn(2, f3=f3((9.0, 64.0, 9.0), OW))
    v = rig.feed(102, f3=f3((9.0, 64.0, 9.0), OW))
    assert _extra(v)["clock_running"] is True
