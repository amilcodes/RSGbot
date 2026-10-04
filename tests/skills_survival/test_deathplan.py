"""Pure death-recovery planning: death points, cause classification, the corpse-run deadline."""

import pytest

from rsg.core.ledger import CoordinateBook, WriterKey
from rsg.core.observation import DeathCause, DeathInfo, HazardKind, HazardObservation, Subtitle
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.testing import make_view, ok
from rsg.core.units import Dimension, Vec3
from rsg.skills.survival.deathplan import DeathPoint, DespawnClock, classify_cause, plan_corpse_run, walk_ticks
from rsg.skills.survival.testing import record_death_point

PEARL = ("minecraft:ender_pearl", None)


def death(dim=Dimension.NETHER, pos=Vec3(60.5, 70.0, 10.5), cause=DeathCause.MOB, remaining=4800, **kw):
    return DeathPoint(entry_id="death_point-1", dimension=dim, pos=pos, cause=cause, despawn_ticks_remaining=remaining, items_dropped={"ender_pearl": 10}, **kw)


KW = dict(speed_bps=4.317, detour=1.4, margin_s=60.0, pickup_ticks=400, portal_ticks=100)


def test_same_dimension_run_is_feasible_and_counts_every_tick():
    d = death(Dimension.OVERWORLD, Vec3(40.5, 64.0, 0.5))
    p = plan_corpse_run(d, Vec3(0.5, 64.0, 0.5), Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert p.feasible and p.reason == "core.ok" and len(p.legs) == 1 and p.legs[0].runs_clock
    blocks, ticks = walk_ticks(Vec3(0.5, 64.0, 0.5), d.pos, speed_bps=4.317, detour=1.4)
    assert p.clock_ticks == ticks + 400 and p.margin_ticks == 1200
    assert p.slack_ticks == 4800 - ticks - 400 - 1200


def test_nether_death_from_the_overworld_freezes_the_overworld_legs():
    d = death(remaining=2000)
    here = Vec3(-200.5, 64.0, 0.5)  # far from the portal: a long Overworld walk
    p = plan_corpse_run(d, here, Dimension.OVERWORLD, ow_portal=Vec3(2.5, 64.0, 0.5), nether_portal=Vec3(0.5, 70.0, 0.5), nether_frozen=True, **KW)
    kinds = [(leg.kind, leg.dimension, leg.runs_clock) for leg in p.legs]
    assert kinds == [("walk", Dimension.OVERWORLD, False), ("portal", Dimension.OVERWORLD, False), ("walk", Dimension.NETHER, True)]
    assert p.feasible  # the 200-block Overworld walk does not run the Nether clock
    assert p.travel_ticks > p.clock_ticks - p.pickup_ticks
    q = plan_corpse_run(d, here, Dimension.OVERWORLD, ow_portal=Vec3(2.5, 64.0, 0.5), nether_portal=Vec3(0.5, 70.0, 0.5), nether_frozen=False, **KW)
    assert not q.feasible and q.reason == "survival.corpse_deadline"


def test_infeasible_when_the_margin_does_not_fit():
    d = death(Dimension.OVERWORLD, Vec3(40.5, 64.0, 0.5), remaining=1500)
    p = plan_corpse_run(d, Vec3(0.5, 64.0, 0.5), Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert not p.feasible and p.reason == "survival.corpse_deadline" and p.slack_ticks < 0


@pytest.mark.parametrize("cause", [DeathCause.LAVA, DeathCause.VOID])
def test_lava_and_void_are_unrecoverable(cause):
    d = death(cause=cause)
    p = plan_corpse_run(d, Vec3(0, 64, 0), Dimension.OVERWORLD, ow_portal=Vec3(0, 64, 0), nether_portal=Vec3(0, 70, 0), nether_frozen=True, **KW)
    assert not p.feasible and p.reason == "survival.death_unrecoverable"


def test_end_death_and_unknown_inputs_fail_closed():
    assert plan_corpse_run(death(Dimension.END), Vec3(0, 64, 0), Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, **KW).reason == "survival.end_death"
    nod = plan_corpse_run(death(remaining=None), Vec3(0, 64, 0), Dimension.NETHER, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert not nod.feasible and nod.reason == "survival.corpse_deadline"
    noport = plan_corpse_run(death(), Vec3(0, 64, 0), Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert not noport.feasible and noport.reason == "survival.travel_failed"
    gone = plan_corpse_run(death(despawned=True), Vec3(0, 64, 0), Dimension.NETHER, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert gone.reason == "survival.death_unrecoverable"
    overridden = plan_corpse_run(death(remaining=None), Vec3(60, 70, 5), Dimension.NETHER, ow_portal=None, nether_portal=None, nether_frozen=True, remaining_ticks=5000, **KW)
    assert overridden.feasible and overridden.remaining_ticks == 5000


def test_classify_cause_priority():
    assert classify_cause(DeathCause.MOB, DeathInfo(dead=True, cause=DeathCause.LAVA)) == (DeathCause.LAVA, "death_screen")
    assert classify_cause(DeathCause.FALL, DeathInfo(dead=True, cause=DeathCause.UNKNOWN)) == (DeathCause.FALL, "death_point")
    lava = HazardObservation(kind=HazardKind.LAVA, position=Vec3(10.2, 64.0, 5.1), confidence=0.9)
    assert classify_cause(DeathCause.UNKNOWN, None, hazards=[lava], death_pos=Vec3(10.5, 64.0, 5.5)) == (DeathCause.LAVA, "hazards")
    far = HazardObservation(kind=HazardKind.LAVA, position=Vec3(30.0, 64.0, 5.0), confidence=0.9)
    assert classify_cause(None, None, hazards=[far], death_pos=Vec3(10.5, 64.0, 5.5)) == (DeathCause.UNKNOWN, "unknown")
    pop = Subtitle(text="Lava pops", key="subtitles.block.lava.pop")
    # a lava sound alone is not evidence (ambient lava is everywhere in the Nether)
    assert classify_cause(None, None, subtitles=[pop]) == (DeathCause.UNKNOWN, "unknown")
    assert classify_cause(DeathCause.UNKNOWN, None, subtitles=[pop], death_pos=Vec3(10.5, 64.0, 5.5)) == (DeathCause.UNKNOWN, "unknown")
    near = HazardObservation(kind=HazardKind.LAVA, position=Vec3(13.0, 64.0, 5.5), confidence=0.9)  # 2.5 blocks
    assert classify_cause(None, None, hazards=[near], death_pos=Vec3(10.5, 64.0, 5.5)) == (DeathCause.UNKNOWN, "unknown")
    assert classify_cause(None, None, subtitles=[pop], hazards=[near], death_pos=Vec3(10.5, 64.0, 5.5)) == (DeathCause.LAVA, "hazards+subtitles")
    # a burning mob is fire, not lava
    burn = Subtitle(text="Burning", key="subtitles.entity.generic.burn")
    assert classify_cause(None, None, subtitles=[burn], hazards=[near], death_pos=Vec3(10.5, 64.0, 5.5)) == (DeathCause.UNKNOWN, "unknown")


def test_unknown_cause_with_lava_sounds_after_the_respawn_still_plans_a_corpse_run():
    d = death(Dimension.OVERWORLD, Vec3(40.5, 64.0, 0.5), cause=DeathCause.UNKNOWN)
    amb = Subtitle(text="Lava", key="subtitles.block.lava.ambient")
    cause, basis = classify_cause(d.cause, None, subtitles=[amb], hazards=(), death_pos=d.pos)
    assert cause is DeathCause.UNKNOWN
    p = plan_corpse_run(d.model_copy(update={"cause": cause}), Vec3(0.5, 64.0, 0.5), Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert p.feasible


def test_a_stale_recorded_figure_is_aged_to_now():
    """No live extra: the remaining time comes from the deadline tick, else the figure minus the entry's age."""
    d = death(Dimension.OVERWORLD, Vec3(40.5, 64.0, 0.5), remaining=4800, stamp_tick=100)
    assert d.remaining_at(100) == 4800 and d.remaining_at(2600) == 2300
    here = Vec3(0.5, 64.0, 0.5)
    fresh = plan_corpse_run(d, here, Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, now_tick=100, **KW)
    stale = plan_corpse_run(d, here, Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, now_tick=3600, **KW)
    assert fresh.feasible and not stale.feasible and stale.reason == "survival.corpse_deadline" and stale.remaining_ticks == 1300
    dl = death(Dimension.OVERWORLD, Vec3(40.5, 64.0, 0.5), remaining=4800, stamp_tick=100, despawn_deadline_tick=5000)
    assert dl.remaining_at(1000) == 4000  # the deadline was written with the figure (a later refresh)
    unknown = death(Dimension.OVERWORLD, Vec3(40.5, 64.0, 0.5), remaining=4800)
    nope = plan_corpse_run(unknown, here, Dimension.OVERWORLD, ow_portal=None, nether_portal=None, nether_frozen=True, now_tick=100, **KW)
    assert not nope.feasible and nope.reason == "survival.corpse_deadline"  # no age basis: fail closed


def test_a_recovered_death_point_is_not_needed():
    p = plan_corpse_run(death(recovered=True), Vec3(60, 70, 5), Dimension.NETHER, ow_portal=None, nether_portal=None, nether_frozen=True, **KW)
    assert not p.feasible and p.reason == "survival.not_needed"


def test_death_point_from_view_prefers_the_live_extra():
    key = WriterKey("worldmodel")
    book = CoordinateBook(key, RunMode.OFFLINE_SIM)
    eid = record_death_point(book, key, Dimension.NETHER, (60.5, 70.0, 10.5), cause=DeathCause.MOB, dropped={PEARL: 10}, remaining_ticks=5000, now_tick=100)
    view = make_view(coords=book.snapshot())
    dp = DeathPoint.from_view(view)
    assert dp is not None and dp.entry_id == eid and dp.cause is DeathCause.MOB and dp.despawn_ticks_remaining == 5000
    assert dp.expected == {PEARL: 10} and dp.dimension is Dimension.NETHER
    live = {"entry_id": eid, "despawn_ticks_remaining": 3100, "recoverable": True}
    view2 = make_view(coords=book.snapshot(), extras={"worldmodel.death_point": ok(live, Provenance.DEAD_RECKONED)})
    assert DeathPoint.from_view(view2).despawn_ticks_remaining == 3100
    assert DeathPoint.from_view(make_view()) is None
    # a newer death supersedes the older one
    record_death_point(book, key, Dimension.OVERWORLD, (0.5, 64.0, 0.5), cause=DeathCause.LAVA, dropped={PEARL: 3}, remaining_ticks=None, now_tick=900)
    dp3 = DeathPoint.from_view(make_view(coords=book.snapshot()))
    assert dp3.cause is DeathCause.LAVA and dp3.items_lost is True and dp3.despawn_ticks_remaining is None


def test_despawn_clock_freezes_for_nether_deaths_in_the_overworld():
    c = DespawnClock(1000, Dimension.NETHER, nether_frozen=True, start_tick=0)
    assert c.advance(100, Dimension.OVERWORLD) == 1000
    assert c.advance(300, Dimension.NETHER) == 800
    assert c.advance(400, None) == 700  # unknown dimension: pessimistic, it runs
    assert c.advance(400, Dimension.NETHER, live=500) == 500  # the world model's live figure wins when lower
    assert c.time_left_after(200, 100) == 200
    o = DespawnClock(1000, Dimension.OVERWORLD, nether_frozen=True, start_tick=0)
    assert o.advance(100, Dimension.NETHER) == 900
