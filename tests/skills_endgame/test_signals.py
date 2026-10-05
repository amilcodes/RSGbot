"""The ``endgame.*`` extras: event-fed readings, the dragon tracker, the supervisor payload
mirrors, and the gates reading them (perch bed, caged-pillar climb)."""

import pytest

from rsg.core.clock import ClockSnapshot
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.observation import BossBar, Detection
from rsg.core.provenance import Provenance
from rsg.core.skill import SkillRegistry
from rsg.core.testing import make_view
from rsg.core.units import Dimension, Facing, Vec3
from rsg.gates import GatedOptionGenerator, GateRegistry
from rsg.gates import signals as S
from rsg.gates.testing import gate_view, reading
from rsg.skills.endgame import ENDGAME_SKILLS, DragonTracker, EndgameSignals
from rsg.skills.endgame.events import (
    ENDGAME_EVENTS,
    AimTargetSet,
    ArrivalClassified,
    BedCoverCleared,
    BedCoverRead,
    CrystalDestroyed,
    CrystalsCounted,
    DigProgress,
    PillarClimbSetup,
    PortalActivated,
    PortalFramesRead,
    RoomVisited,
)
from rsg.skills.endgame.signals import (
    EXTRA_DIG,
    EXTRA_END_ARRIVAL,
    EXTRA_PORTAL_FRAMES,
    EXTRA_STRONGHOLD_SEARCH,
    SUPERVISOR_PAYLOAD_MIRRORS,
)
from rsg.supervisor import signals as SUP


def test_event_kinds_are_namespaced_and_unique():
    kinds = [e.kind for e in ENDGAME_EVENTS]
    assert len(set(kinds)) == len(kinds) and all(k.startswith("endgame.") for k in kinds)


def test_supervisor_payload_mirrors_match_the_supervisor():
    for key, mirror in SUPERVISOR_PAYLOAD_MIRRORS.items():
        theirs = SUP.SUPERVISOR_PAYLOADS[key]
        assert set(mirror.model_fields) == set(theirs.model_fields), key


def sig_with(*events, now=100):
    sig = EndgameSignals()
    bus = EventBus("t")
    sig.attach(bus)
    for e in events:
        bus.publish(e)
    view = make_view()
    return sig, view


def payload_ok(sig, key, view, tick=100):
    r = sig.reading(key, view, now_tick=tick)
    assert r is not None and r.known
    return r


def test_supervisor_readings_validate_against_supervisor_models():
    sig, view = sig_with(
        DigProgress(skill="endgame.dig_to_stronghold", tick=10, bedrock_reached=True, stone_bricks_seen=False, feet_y=5, result="bedrock"),
        PortalFramesRead(skill="endgame.portal_room", tick=11, visible=True, filled=11, total=12, center=(1, 2, 3)),
        RoomVisited(skill="endgame.stronghold_dfs", tick=12, room_id=4, parent_id=3, depth=7, depth_below_five_way=2, exits=3, kind_hint="room", center=(0.0, 30.0, 0.0)),
        ArrivalClassified(skill="endgame.end_arrival", tick=13, arrival="gap"),
    )
    dig = SUP.DigState.model_validate(payload_ok(sig, EXTRA_DIG, view).value)
    assert dig.bedrock_reached and not dig.stone_bricks_seen
    frames = SUP.PortalFrames.model_validate(payload_ok(sig, EXTRA_PORTAL_FRAMES, view).value)
    assert frames.filled == 11 and frames.total == 12
    search = SUP.StrongholdSearch.model_validate(payload_ok(sig, EXTRA_STRONGHOLD_SEARCH, view).value)
    assert search.depth_rooms == 2  # rooms below the last five-way (the supervisor's meaning)
    arr = SUP.EndArrival.model_validate(payload_ok(sig, EXTRA_END_ARRIVAL, view).value)
    assert arr.kind == "gap"
    assert all(p.key for p in sig.providers())


def test_portal_activation_marks_every_frame_filled():
    sig, view = sig_with(
        PortalFramesRead(skill="endgame.portal_room", tick=1, visible=True, filled=11, total=12, center=None),
        PortalActivated(skill="endgame.portal_room", tick=2, center=None),
    )
    assert payload_ok(sig, EXTRA_PORTAL_FRAMES, view).value["filled"] == 12


def test_crystal_count_needs_a_complete_count():
    sig, view = sig_with(CrystalsCounted(skill="endgame.shoot_crystals", tick=1, alive=2, destroyed_total=5, complete=False))
    assert sig.reading(S.EXTRA_CRYSTALS_ALIVE, view, now_tick=2) is None  # unseen pillars: unknown, never 0
    bus = EventBus("t2")
    sig.attach(bus)
    bus.publish(CrystalsCounted(skill="endgame.caged_crystal", tick=3, alive=2, destroyed_total=8, complete=True))
    assert payload_ok(sig, S.EXTRA_CRYSTALS_ALIVE, view, 4).value == 2
    bus.publish(CrystalDestroyed(skill="endgame.caged_crystal", tick=5, bearing=10.0, caged=True, shots=1))
    assert payload_ok(sig, S.EXTRA_CRYSTALS_ALIVE, view, 6).value == 1


def test_bed_cover_keeps_the_f3_provenance_and_ages_out():
    sig, view = sig_with(BedCoverRead(skill="endgame.perch_bed", tick=100, block_id="minecraft:obsidian", between_player_and_pillow=True, pillow=(1, 2, 3), cover=(1, 3, 2), provenance=Provenance.PIXEL_OVERLAY.value))
    r = payload_ok(sig, S.EXTRA_BED_COVER, view, 110)
    assert r.provenance is Provenance.PIXEL_OVERLAY and r.value["between_player_and_pillow"]
    assert sig.reading(S.EXTRA_BED_COVER, view, now_tick=100 + sig.situational_age_ticks + 1) is None
    bus = EventBus("t")
    sig.attach(bus)
    bus.publish(BedCoverCleared(skill="endgame.perch_bed", tick=111))
    assert sig.reading(S.EXTRA_BED_COVER, view, now_tick=112) is None


def test_pillar_climb_and_aim_target():
    sig, view = sig_with(
        PillarClimbSetup(skill="endgame.caged_crystal", tick=5, water_at_base=True, water_cell=(1, 60, 2)),
        AimTargetSet(skill="endgame.shoot_crystals", tick=5, target="end_crystal", provenance=Provenance.SIM.value),
    )
    assert payload_ok(sig, S.EXTRA_PILLAR_CLIMB, view, 6).value == {"water_at_base": True}
    assert payload_ok(sig, S.EXTRA_AIM_TARGET, view, 6).value == "end_crystal"


# --- the dragon tracker ----------------------------------------------------------------------------------------------


def clock(tick: int) -> ClockSnapshot:
    return ClockSnapshot(igt_ticks=tick, igt_exact=True, rta_seconds=tick / 20, paused=False, loading=False, pause_count=0, paused_seconds=0.0, day_time_ticks=None)


def view_at(tick, *, dets=(), boss=None, dim=Dimension.END, pos=Vec3(10.0, 60.0, 0.5), facing=Facing(90.0, -10.0)):
    fields = dict(dimension=reading(dim), position=reading(pos), facing=reading(facing), detections=reading(tuple(dets)))
    if boss is not None:
        fields["bossbar"] = reading(BossBar(name="Ender Dragon", fraction=boss))
    return make_view(**fields).evolve(clock=clock(tick))


def dragon(*tags, dist=10.0, yaw=0.0):
    return Detection(cls="entity.minecraft.ender_dragon", confidence=0.9, distance_est=dist, yaw_offset_deg=yaw, pitch_offset_deg=0.0, tags=tags)


_EFACTS = None


def tracker(**tuning) -> DragonTracker:
    """A tracker whose game numbers come from the facts (fountain, eye height, animation)."""
    global _EFACTS
    if _EFACTS is None:
        from rsg.knowledge.facts import load_fact_base
        from rsg.skills.endgame import EndgameFacts

        _EFACTS = EndgameFacts(load_fact_base())
    return DragonTracker.from_facts(_EFACTS, **tuning)


def test_tracker_game_numbers_come_from_the_facts():
    t = tracker()
    assert t.fountain_xz == (0.0, 0.0) and t.death_animation_ticks == 200
    assert t.eye_height == pytest.approx(1.62) and t.perch_radius == pytest.approx(6.0)
    with pytest.raises(TypeError):
        DragonTracker()  # type: ignore[call-arg]  # no literal defaults for game numbers


def test_tracker_follows_the_detector_tags_and_counts_perches():
    t = tracker()
    assert t.reading_for(view_at(0)) is None  # nothing seen: unknown, never "flying"
    assert t.observe(view_at(1, dets=[dragon("flying")])).mode is S.DragonMode.FLYING
    assert t.observe(view_at(2, dets=[dragon("perched")])).mode is S.DragonMode.PERCHED
    st = t.observe(view_at(3, dets=[dragon("flying")]))
    assert st.mode is S.DragonMode.FLYING and st.perches_completed == 1
    r = t.reading_for(view_at(4, dets=[dragon("flying")]))
    assert r is not None and r.provenance is Provenance.CALCULATED
    S.DragonState.model_validate(r.value)


def test_tracker_untagged_still_dragon_over_the_fountain_is_perched():
    t = tracker(still_ticks=10)
    # the player at (10, 60, 0.5) looking west (yaw 90): a dragon 10 blocks ahead is over the fountain
    for k in range(0, 24, 2):
        st = t.observe(view_at(k, dets=[dragon(dist=10.0)]))
    assert st is not None and st.mode is S.DragonMode.PERCHED
    t2 = tracker(still_ticks=10)
    for k in range(0, 24, 2):
        st2 = t2.observe(view_at(k, dets=[dragon(dist=30.0)]))  # 20 blocks past the fountain
    assert st2 is not None and st2.mode is S.DragonMode.FLYING


def test_tracker_dying_then_dead_after_the_animation():
    t = tracker()
    t.observe(view_at(0, dets=[dragon("perched")], boss=0.2))
    assert t.observe(view_at(10, dets=[dragon()], boss=0.0)).mode is S.DragonMode.DYING
    assert t.observe(view_at(100)).mode is S.DragonMode.DYING  # gone from view, animation not over
    assert t.observe(view_at(215)).mode is S.DragonMode.DEAD


def test_tracker_forgets_a_dragon_out_of_sight():
    t = tracker(memory_ticks=40)
    t.observe(view_at(0, dets=[dragon("perched")]))
    assert t.observe(view_at(30)).mode is S.DragonMode.PERCHED
    assert t.observe(view_at(80)) is None  # stale: unknown
    # not in the End: the state is not updated
    t3 = tracker()
    assert t3.observe(view_at(0, dets=[dragon("perched")], dim=Dimension.OVERWORLD)) is None


# --- the gates read these signals -------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def gen():
    return GatedOptionGenerator(GateRegistry(FactBase.load_core(), bus=EventBus("g")), EventBus("g"))


@pytest.fixture(scope="module")
def skills():
    reg = SkillRegistry()
    for s in ENDGAME_SKILLS:
        reg.register(s)
    return reg


def offered(gen, skills, **extras):
    # hazards and detections read (nothing near): the lava and enderman gates are inactive
    v = gate_view(dimension=Dimension.END, phase="dragon", extras=extras, hazards=(), detections=())
    return set(gen.options(v, None, skills).offered_names())


def test_perch_bed_needs_the_published_cover_reading(gen, skills):
    sig, view = sig_with(BedCoverRead(skill="endgame.perch_bed", tick=100, block_id="minecraft:obsidian", between_player_and_pillow=True, pillow=None, cover=None, provenance=Provenance.SIM.value))
    cover = sig.reading(S.EXTRA_BED_COVER, view, now_tick=101)
    base = {S.EXTRA_DRAGON: {"mode": "perched"}, S.EXTRA_CRYSTALS_ALIVE: 0}
    assert "endgame.perch_bed" not in offered(gen, skills, **base)
    assert "endgame.perch_bed" in offered(gen, skills, **base, **{S.EXTRA_BED_COVER: cover})
    # crystals alive or a flying dragon: no bed, and no melee either
    flying = offered(gen, skills, **{S.EXTRA_DRAGON: {"mode": "flying"}, S.EXTRA_CRYSTALS_ALIVE: 0, S.EXTRA_BED_COVER: cover})
    assert "endgame.perch_bed" not in flying and "endgame.perch_melee" not in flying
    assert "endgame.perch_melee" in offered(gen, skills, **base)


def test_caged_climb_is_the_pillar_gate_exception_only_with_water(gen, skills):
    flying = {S.EXTRA_DRAGON: {"mode": "flying"}}
    assert "endgame.caged_crystal" not in offered(gen, skills, **flying)
    sig, view = sig_with(PillarClimbSetup(skill="endgame.caged_crystal", tick=5, water_at_base=True, water_cell=(1, 60, 2)))
    water = sig.reading(S.EXTRA_PILLAR_CLIMB, view, now_tick=6)
    names = offered(gen, skills, **flying, **{S.EXTRA_PILLAR_CLIMB: water})
    assert "endgame.caged_crystal" in names
    # crystals are never punched and pearls never thrown in the End: no such skill is offered
    assert not any("punch" in n or "pearl" in n for n in names)
