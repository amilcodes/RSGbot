"""Safety cuts 2026-10-09, item 3: the generic back-away (reflex.retreat_and_eat) never fires without a perceived
threat (a hostile alarm, detection or fresh subtitle, or damage no fall / fire / poison explains). Live S1: it ran
12 times and each ended reflex.no_threat (e.g. 155613-direct: alarm.health_drop "health 14 -> 10 within 1 s" after a
fall offered it and the coded screen ran it 3 times). Eating when hungry stays (survival.eat, the hungry rule).
"""

from rsg.arbiter.testing import arbiter_view, offer, option_set
from rsg.arbiter.coded import CodedScheduler
from rsg.core.observation import Detection, F3Readout, HudState, Subtitle, SubtitleDirection
from rsg.core.outcome import Issuer
from rsg.core.ruleset import TimingTier
from rsg.core.events import SkillStarted
from rsg.core.units import Dimension, Facing, Vec3
from rsg.supervisor.events import ReflexWithheld
from rsg.supervisor.testing import ScriptedSkill, build_executive, make_spec, sup_view

RETREAT = "reflex.retreat_and_eat"


def ow(tick=0, **kw):
    kw.setdefault("dimension", Dimension.OVERWORLD)
    return sup_view(tick, **kw)


def f3(y=72.0):
    return F3Readout(xyz=Vec3(10.5, y, -3.5), facing=Facing(90.0, 0.0))


def skill(name):
    return ScriptedSkill(make_spec(name))


def started(rig):
    return [(e.skill, e.issued_by) for e in rig.events(SkillStarted)]


async def test_a_fall_never_backs_the_player_away():
    reflex = skill(RETREAT)
    rig = build_executive(reflex, skill("overworld.craft_kit"), view=ow(0, hud=HudState(health=20, hunger=20), f3=f3(72.0)))
    await rig.executive.step()
    rig.set_view(ow(4, seq=2, hud=HudState(health=20, hunger=20), f3=f3(70.0)))
    await rig.executive.step()
    rig.set_view(ow(8, seq=3, hud=HudState(health=14, hunger=20), f3=f3(66.0)))  # a 6-block fall, 6 HP
    rep = await rig.executive.step()
    assert {"alarm.health_drop", "alarm.hit_taken"} & {h.alarm_id for h in rep.alarms}
    assert reflex.runs == [] and (rep.call is None or rep.call.skill != RETREAT)
    assert not [a for a in rig.supervisor.actions.pending() if a.skill == RETREAT]
    w = rig.events(ReflexWithheld)
    assert w and w[0].reflex == RETREAT and "no threat" in w[0].reason


async def test_low_health_alone_never_backs_the_player_away():
    reflex = skill(RETREAT)
    rig = build_executive(reflex, skill("overworld.craft_kit"), view=ow(0, hud=HudState(health=6, hunger=20), f3=f3()))
    rep = await rig.executive.step()
    assert "alarm.low_health" in {h.alarm_id for h in rep.alarms}
    assert reflex.runs == [] and (rep.call is None or rep.call.skill != RETREAT)
    assert any(e.alarm_id == "alarm.low_health" for e in rig.events(ReflexWithheld))


async def test_a_heard_mob_still_gets_the_back_away():
    reflex = skill(RETREAT)
    groan = Subtitle(text="Zombie groans", key="entity.zombie.ambient", direction=SubtitleDirection.NONE, age_s=0.2)
    rig = build_executive(reflex, skill("overworld.craft_kit"), view=ow(0, hud=HudState(health=6, hunger=20), f3=f3(), subtitles=(groan,)))
    rep = await rig.executive.step()
    assert rep.call is not None and rep.call.skill == RETREAT
    assert not rig.events(ReflexWithheld)


async def test_realtime_low_health_alone_runs_no_reflex():
    reflex = skill(RETREAT)
    rig = build_executive(reflex, skill("overworld.craft_kit"), tier=TimingTier.REALTIME, view=ow(0, hud=HudState(health=6, hunger=20), f3=f3()))
    await rig.executive.step()
    assert (RETREAT, Issuer.REFLEX) not in started(rig)
    assert rig.events(ReflexWithheld)


async def test_coded_low_health_rule_eats_instead_of_backing_away_from_nothing():
    os_ = option_set(offer("overworld.mine_iron", 3.0), offer(RETREAT, 0.5), offer("survival.eat", 0.5))
    d = await CodedScheduler().choose(arbiter_view(health=4.0, hunger=15), None, os_)
    assert d.chosen == "survival.eat"
    zombie = (Detection(cls="entity.minecraft.zombie", yaw_offset_deg=5.0, distance_est=4.0, confidence=0.95),)
    d = await CodedScheduler().choose(arbiter_view(health=4.0, hunger=15, detections=zombie), None, os_)
    assert d.chosen == RETREAT
    # a neutral mob (an unprovoked enderman) is no threat
    ender = (Detection(cls="entity.minecraft.enderman", yaw_offset_deg=5.0, distance_est=4.0, confidence=0.95),)
    d = await CodedScheduler().choose(arbiter_view(health=4.0, hunger=15, detections=ender), None, os_)
    assert d.chosen == "survival.eat"
