"""Hostile-mob subtitle alarms and the threat-response wiring: matching, refire, quiet windows,
advisories by tier, merged cues, absorption, protected skills, follow-ups and gate fallbacks."""

import asyncio
import json
import os
import zipfile

import pytest

from rsg.core.catalogs import load_alarms
from rsg.core.directive import RiskPolicy
from rsg.core.events import AlarmRaised, EventBus, MemorySink, PauseStarted, SkillFinished, SkillStarted
from rsg.core.observation import F3Readout, HazardKind, HudState, Subtitle, SubtitleDirection
from rsg.core.outcome import Issuer, Outcome
from rsg.core.ruleset import TimingTier
from rsg.core.units import Dimension, Facing, Vec3
from rsg.skills.survival import FIGHT_THREAT, THREAT_RESPONSE
from rsg.skills.survival.events import ThreatAssessed
from rsg.supervisor import AlarmWatchdog, validate_alarm
from rsg.supervisor.alarms import SubtitleMatcher
from rsg.supervisor.events import AlarmSuppressed, ForcedActionDropped, ThreatAdvisoryQueued
from rsg.supervisor.testing import ScriptedSkill, build_executive, evidence, hazard, make_spec, sup_view

HOSTILE = [a for a in load_alarms().alarms if a.id.startswith("alarm.hostile.") and a.trigger.kind == "subtitle"]
SEEN = [a for a in load_alarms().alarms if a.id.startswith("alarm.hostile.seen_")]


def wd(tier=TimingTier.PAUSE, lang=None):
    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    pol = RiskPolicy()
    return AlarmWatchdog(tier, bus, risk=lambda: pol, lang=lang), sink


def ids(hits):
    return [h.alarm_id for h in hits]


def groan(key="entity.zombie.ambient", *, text="Zombie groans", direction=SubtitleDirection.NONE, age=0.2):
    return Subtitle(text=text, key=key, direction=direction, age_s=age)


def f3(yaw=90.0, pos=(10.5, 40.0, -3.5)):
    return F3Readout(xyz=Vec3(*pos), facing=Facing(yaw, 0.0))


# --- the data -------------------------------------------------------------------------------------------------------


def test_hostile_alarms_have_the_threat_schema_and_validate():
    assert len(HOSTILE) == 22
    kinds = set()
    for a in HOSTILE:
        p = validate_alarm(a)
        assert a.trigger.kind == "subtitle" and p["key"].startswith("subtitles.entity.")
        assert p["severity"] in ("attack", "presence") and p["directional"] is True
        assert a.action_for(TimingTier.PAUSE) == "pause" and a.realtime_tier_action == "reflex.retreat_and_eat"
        assert float(p["refire_s"]) == (3.0 if p["severity"] == "attack" else 15.0)
        kinds.add(p["mob_class"])
    assert {"zombie", "skeleton", "spider", "piglin", "zombified_piglin", "hoglin", "magma_cube", "wither_skeleton", "witch", "silverfish"} <= kinds
    # the existing ids are untouched
    assert {"alarm.health_drop", "alarm.creeper_hiss", "alarm.blaze_shoots", "alarm.ghast_shoots", "alarm.enderman_provoked"} <= {a.id for a in load_alarms().alarms}
    # hostile mobs seen approaching: detection alarms, never for the neutral classes
    assert len(SEEN) == 13
    for a in SEEN:
        p = validate_alarm(a)
        assert a.trigger.kind == "detection" and p["severity"] == "seen" and float(p["blocks"]) == 12.0
        assert not any(n in p["cls_prefix"] for n in ("piglin", "enderman"))


def test_validate_alarm_rejects_bad_threat_params():
    a = HOSTILE[0]
    for bad in ({"severity": "loud"}, {"threat_kind": "laser"}, {"events": "entity.zombie.ambient"}, {"refire_s": -1}, {"max_age_s": "soon"}):
        b = a.model_copy(update={"trigger": a.trigger.model_copy(update={"params": {**a.trigger.params, **bad}})})
        with pytest.raises(ValueError):
            validate_alarm(b)
    missing = a.model_copy(update={"trigger": a.trigger.model_copy(update={"params": {"key": a.trigger.params["key"]}})})
    with pytest.raises(ValueError):
        validate_alarm(missing)


def _jar():
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar or not os.path.exists(jar):
        pytest.skip("RSG__PATHS__CLIENT_JAR_PATH not set: the subtitle keys cannot be checked against the 1.16.1 jar")
    with zipfile.ZipFile(jar) as z:
        return json.loads(z.read("assets/minecraft/lang/en_us.json"))


def _sounds_json():
    """The launcher's 1.16 asset-index sounds.json (the jar carries none), when installed."""
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH", "")
    root = os.path.dirname(os.path.dirname(os.path.dirname(jar)))
    idx = os.path.join(root, "assets", "indexes", "1.16.json")
    if not os.path.exists(idx):
        return None
    with open(idx, encoding="utf-8") as f:
        h = json.load(f)["objects"]["minecraft/sounds.json"]["hash"]
    path = os.path.join(root, "assets", "objects", h[:2], h)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def test_every_hostile_key_is_in_the_jar_with_unique_text_and_its_events():
    lang = _jar()
    subs = {k: v for k, v in lang.items() if k.startswith("subtitles.")}
    texts = list(subs.values())
    for a in HOSTILE:
        key = a.trigger.params["key"]
        assert key in lang, key
        assert texts.count(lang[key]) == 1, (key, lang[key])  # pixel perception can name it
    sounds = _sounds_json()
    if sounds is None:
        return
    for a in HOSTILE:
        key = a.trigger.params["key"]
        events = set(a.trigger.params["events"])
        using = {e for e, v in sounds.items() if v.get("subtitle") == key}
        assert events == using, (a.id, events, using)


# --- matching ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["subtitles.entity.zombie.ambient", "entity.zombie.ambient"])
def test_hostile_key_matches_in_prefixed_and_stem_form(key):
    w, sink = wd()
    hits = w.check(sup_view(0, subtitles=(groan(key, direction=SubtitleDirection.LEFT),), f3=f3(yaw=135.0)))
    assert ids(hits) == ["alarm.hostile.zombie_groans"]
    h = hits[0]
    assert h.subtitle.direction is SubtitleDirection.LEFT and h.facing_yaw == 135.0 and h.position == Vec3(10.5, 40.0, -3.5)
    assert h.mob_class == "zombie" and h.severity == "presence" and h.is_hostile
    assert sink.events[-1].alarm_id == "alarm.hostile.zombie_groans"


def test_shared_stem_events_and_the_text_fallback():
    # the magma cube's jump shows the squish line: an event key matches, and a None key matches by text
    w, _ = wd(lang={"subtitles.entity.magma_cube.squish": "Cube boings", "subtitles.entity.zombie.ambient": "Shambler moans"})
    assert ids(w.check(sup_view(0, subtitles=(groan("entity.magma_cube.jump", text="Cube boings"),)))) == ["alarm.hostile.magma_cube_squishes"]
    w2, _ = wd(lang={"subtitles.entity.magma_cube.squish": "Cube boings"})
    assert ids(w2.check(sup_view(0, subtitles=(Subtitle(text="Cube boings", key=None, age_s=0.1),)))) == ["alarm.hostile.magma_cube_squishes"]
    # no language table: a None key never matches (never guessed)
    w3, _ = wd()
    assert w3.check(sup_view(0, subtitles=(Subtitle(text="Cube boings", key=None, age_s=0.1),))) == []
    m = SubtitleMatcher({"subtitles.entity.zombie.ambient": "Shambler moans"})
    p = {"key": "subtitles.entity.zombie.ambient"}
    assert m.matches(Subtitle(text="Shambler moans", key=None), p) and not m.matches(Subtitle(text="Shambler moans", key="entity.husk.ambient"), p)


def test_per_alarm_freshness_and_refire():
    w, _ = wd()
    assert w.check(sup_view(0, subtitles=(groan(age=1.6),))) == []  # older than max_age_s 1.5
    assert ids(w.check(sup_view(20, seq=2, subtitles=(groan(),)))) == ["alarm.hostile.zombie_groans"]
    assert w.check(sup_view(20 + 10 * 20, seq=3, subtitles=(groan(),))) == []  # presence refire 15 s
    assert ids(w.check(sup_view(20 + 16 * 20, seq=4, subtitles=(groan(),)))) == ["alarm.hostile.zombie_groans"]
    shoot = groan("entity.skeleton.shoot", text="Skeleton shoots")
    assert ids(w.check(sup_view(1000, seq=5, subtitles=(shoot,)))) == ["alarm.hostile.skeleton_shoots"]
    assert ids(w.check(sup_view(1000 + 61, seq=6, subtitles=(shoot,)))) == ["alarm.hostile.skeleton_shoots"]  # attack refire 3 s


def test_quiet_window_silences_the_class_but_never_damage():
    w, _ = wd()
    w.suppress("zombie", 600)
    v = sup_view(100, subtitles=(groan(),), hud=HudState(health=20, hunger=20))
    assert w.check(v) == []
    hits = w.check(sup_view(110, seq=2, subtitles=(groan(),), hud=HudState(health=14, hunger=20)))
    assert ids(hits) == ["alarm.health_drop", "alarm.hit_taken"]  # damage alarms are never silenced
    assert ids(w.check(sup_view(601, seq=3, subtitles=(groan(),)))) == ["alarm.hostile.zombie_groans"]
    w.suppress("alarm.hostile.spider_hisses", 2000)
    assert w.check(sup_view(700, seq=4, subtitles=(groan("entity.spider.ambient", text="Spider hisses"),))) == []


def test_quiet_window_never_silences_attack_lines_or_sightings():
    """A walled-off piglin that re-angers, a skeleton that shoots, a zombie seen walking up after the box
    was reopened: the class's quiet window covers its ambient lines only."""
    from rsg.core.observation import Detection

    w, _ = wd()
    for cls in ("piglin", "skeleton", "zombie"):
        w.suppress(cls, 10_000)
    angry = groan("entity.piglin.angry", text="Piglin snorts angrily")
    shoot = groan("entity.skeleton.shoot", text="Skeleton shoots")
    hits = w.check(sup_view(100, subtitles=(angry, shoot, groan())))
    assert sorted(ids(hits)) == ["alarm.hostile.piglin_angry", "alarm.hostile.skeleton_shoots"]  # the groan stays quiet
    seen = (Detection(cls="entity.minecraft.zombie", confidence=1.0, distance_est=5.0),)
    assert "alarm.hostile.seen_zombie" in ids(w.check(sup_view(200, seq=2, detections=seen)))


def test_quiet_window_ends_when_the_player_leaves_the_spot():
    w, _ = wd()
    w.suppress("zombie", 10_000, at=Vec3(10.5, 40.0, -3.5), radius=2.0)
    assert w.check(sup_view(100, subtitles=(groan(),), f3=f3())) == []  # still where it was resolved
    moved = f3(pos=(14.5, 40.0, -3.5))
    assert ids(w.check(sup_view(400, seq=2, subtitles=(groan(),), f3=moved))) == ["alarm.hostile.zombie_groans"]
    # and the window is gone for good once left (back at the spot, a new groan past the refire fires again)
    assert ids(w.check(sup_view(800, seq=3, subtitles=(groan(),), f3=f3()))) == ["alarm.hostile.zombie_groans"]


def test_presence_alarms_quiet_inside_a_verified_shelter_but_attacks_are_not():
    w, _ = wd()
    sealed = {"survival.enclosure": {"walled_in": True, "roofed": True, "interior_height_blocks": 2.0, "wall_thickness_blocks": 1, "interior_width_blocks": 3.0}}
    assert w.check(sup_view(0, subtitles=(groan(),), extras=sealed)) == []
    angry = groan("entity.piglin.angry", text="Piglin snorts angrily")
    assert ids(w.check(sup_view(10, seq=2, subtitles=(angry,), extras=sealed))) == ["alarm.hostile.piglin_angry"]
    w2, _ = wd()
    open_ = {"survival.enclosure": {"walled_in": False, "roofed": False}}
    assert ids(w2.check(sup_view(0, subtitles=(groan(),), extras=open_))) == ["alarm.hostile.zombie_groans"]


# --- the executive ------------------------------------------------------------------------------------------------


def ow_view(tick=0, **kw):
    """An Overworld view (an unknown dimension fails the End's first-perch gate closed, which removes
    every shelter skill, the threat response included)."""
    kw.setdefault("dimension", Dimension.OVERWORLD)
    return sup_view(tick, **kw)


def threat_skill(fn=None, **kw):
    return ScriptedSkill(THREAT_RESPONSE.spec, fn, **kw)


def other(name="overworld.craft_kit", fn=None, **kw):
    return ScriptedSkill(make_spec(name), fn, **kw)


def started(rig):
    return [(e.skill, e.issued_by) for e in rig.events(SkillStarted)]


async def test_pause_tier_groan_pauses_and_offers_threat_response_with_the_cue():
    tr = threat_skill()
    rig = build_executive(tr, other(), view=ow_view(0, subtitles=(groan(direction=SubtitleDirection.RIGHT),), f3=f3(yaw=45.0), hud=HudState(health=18, hunger=20)))
    rep = await rig.executive.step()
    assert [h.alarm_id for h in rep.alarms] == ["alarm.hostile.zombie_groans"]
    assert rig.events(PauseStarted)[0].reason == "alarm"
    assert rep.call.skill == "survival.threat_response" and not rig.harness.clock.paused
    cues = rep.call.params["cues"]
    assert cues[0]["mob_class"] == "zombie" and cues[0]["arrow"] == "right" and cues[0]["yaw"] == 45.0 and cues[0]["health"] == 18
    assert rep.call.params["mode"] == "pause"
    assert rig.events(ThreatAdvisoryQueued)[-1].paused is True
    assert "reflex.retreat_and_eat" not in rep.option_set.offered_names()


async def test_one_frame_two_mobs_merge_into_one_advisory():
    tr = threat_skill()
    subs = (groan(), groan("entity.skeleton.shoot", text="Skeleton shoots", direction=SubtitleDirection.LEFT))
    rig = build_executive(tr, other(), view=ow_view(0, subtitles=subs, f3=f3()))
    rep = await rig.executive.step()
    assert sorted(ids(rep.alarms)) == ["alarm.hostile.skeleton_shoots", "alarm.hostile.zombie_groans"]
    cues = rep.call.params["cues"]
    assert [c["mob_class"] for c in cues] == ["skeleton", "zombie"]  # attack severity first
    assert len([e for e in rig.events(ThreatAdvisoryQueued) if e.source_id == "alarm.hostile"]) == 1


async def test_health_drop_offers_threat_response_and_the_reflex_without_it():
    tr = threat_skill()
    rig = build_executive(tr, other(), view=ow_view(0, hud=HudState(health=20, hunger=20)))
    await rig.executive.step()
    rig.set_view(ow_view(10, seq=2, hud=HudState(health=14, hunger=20), f3=f3()))
    rep = await rig.executive.step()
    assert "alarm.health_drop" in ids(rep.alarms) and rep.call.skill == "survival.threat_response"
    assert rep.call.params["cues"][0]["severity"] == "damage"
    # without the survival skill registered, the reflex is offered as before
    reflex = other("reflex.retreat_and_eat")
    rig2 = build_executive(reflex, other(), view=ow_view(0, hud=HudState(health=20, hunger=20)))
    await rig2.executive.step()
    rig2.set_view(ow_view(10, seq=2, hud=HudState(health=14, hunger=20)))
    rep2 = await rig2.executive.step()
    assert rep2.call.skill == "reflex.retreat_and_eat"


def _long_run(gate, n=60, seen=None):
    async def long_run(ctx):
        gate.set()
        for _ in range(n):
            if ctx.cancel.cancelled or not ctx.body.lease_active:
                break
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.003)
        if seen is not None:
            seen.setdefault(ctx.call.skill, []).append(ctx.cancel.cancelled)
        return Outcome.succeeded(ctx.call, [evidence()])

    return long_run


async def test_a_running_threat_skill_absorbs_hits_of_its_own_class():
    gate = asyncio.Event()
    tr = threat_skill(_long_run(gate))
    rig = build_executive(tr, other(), view=ow_view(0, subtitles=(groan(),), f3=f3(), hud=HudState(health=20, hunger=20)))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    pauses = len(rig.events(PauseStarted))
    # the zombie it is answering hits and groans again (20 s later: past the refire)
    rig.set_view(ow_view(400, seq=2, subtitles=(groan(),), f3=f3(), hud=HudState(health=17.5, hunger=20)))
    await asyncio.wait_for(task, 5)
    assert len(rig.events(PauseStarted)) == pauses  # not paused again
    done = [e for e in rig.events(SkillFinished) if e.skill == "survival.threat_response"]
    assert done and done[-1].status == "succeeded"  # never cancelled
    assert any(e.absorbed for e in rig.events(ThreatAdvisoryQueued))


async def test_another_class_attack_line_cancels_a_running_threat_skill():
    """A skeleton shooting while the threat response deals with a zombie: pause, cancel, re-assess
    with both cues (the zombie's response does not cover the skeleton)."""
    gate = asyncio.Event()
    seen = {}
    tr = threat_skill(_long_run(gate, seen=seen))
    rig = build_executive(tr, other(), view=ow_view(0, subtitles=(groan(),), f3=f3()))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    pauses = len(rig.events(PauseStarted))
    rig.set_view(ow_view(400, seq=2, subtitles=(groan("entity.skeleton.shoot", text="Skeleton shoots"),), f3=f3()))
    await asyncio.wait_for(task, 5)
    assert len(rig.events(PauseStarted)) > pauses
    assert seen["survival.threat_response"] == [True]  # cancelled
    adv = next(a for a in rig.supervisor.actions.pending() if a.skill == "survival.threat_response")
    assert {c["mob_class"] for c in adv.params["cues"]} == {"skeleton", "zombie"}


async def test_creeper_hiss_during_a_fight_pauses_and_cancels_it():
    """The fight watches its own target only: a creeper hissing behind the player is a new threat."""
    gate = asyncio.Event()
    seen = {}
    fight = ScriptedSkill(FIGHT_THREAT.spec, _long_run(gate, 80, seen))
    tr = threat_skill()
    rig = build_executive(fight, tr, other(), view=ow_view(0, f3=f3(), hazards=(), hud=HudState(health=20, hunger=20)))
    from rsg.supervisor import ActionSource, ForcedAction

    rig.supervisor.actions.push(ForcedAction(source=ActionSource.ALARM, source_id="threat.follow_up", skill="survival.fight_threat", params={"target_cls": "zombie"}))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    hiss = groan("entity.creeper.primed", text="Creeper hisses", direction=SubtitleDirection.LEFT)
    rig.set_view(ow_view(40, seq=2, subtitles=(hiss,), f3=f3(), hazards=(), hud=HudState(health=20, hunger=20)))
    await asyncio.wait_for(task, 5)
    assert [e.reason for e in rig.events(PauseStarted)][-1:] == ["alarm"]
    assert seen["survival.fight_threat"] == [True]  # cancelled
    adv = next(a for a in rig.supervisor.actions.pending() if a.skill == "survival.threat_response")
    assert adv.params["cues"][0]["mob_class"] == "creeper" and adv.params["cues"][0]["arrow"] == "left"
    assert not any(e.absorbed for e in rig.events(ThreatAdvisoryQueued))


async def test_alarm_pause_revokes_the_running_lease_so_the_skill_cannot_resume():
    """A motor step inside the skill reaches its own pause just after the alarm's: as it unwinds it
    must not resume the world (Stepper.finish resumes only with its lease active)."""
    gate = asyncio.Event()
    seen = {}

    async def stepping(ctx):
        gate.set()
        for _ in range(200):
            if ctx.cancel.cancelled:
                break
            await asyncio.sleep(0.003)
        seen["lease_active"] = ctx.body.lease_active
        return Outcome.succeeded(ctx.call, [evidence()])

    work = other("overworld.craft_kit", stepping)
    rig = build_executive(work, threat_skill(), view=ow_view(0, f3=f3()))
    from rsg.supervisor import ActionSource, ForcedAction

    rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="test", skill="overworld.craft_kit"))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    rig.set_view(ow_view(40, seq=2, subtitles=(groan(),), f3=f3()))
    await asyncio.wait_for(task, 5)
    assert seen["lease_active"] is False
    assert rig.executive._alarm_paused and rig.harness.clock.paused  # the decision comes next, world frozen


async def test_presence_hit_during_a_protected_skill_queues_without_pausing():
    gate = asyncio.Event()

    async def seal(ctx):
        gate.set()
        for _ in range(40):
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.003)
        return Outcome.succeeded(ctx.call, [evidence()])

    sealing = other("survival.seal_in", seal)
    tr = threat_skill()
    rig = build_executive(sealing, tr)
    from rsg.supervisor import ActionSource, ForcedAction

    rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="test", skill="survival.seal_in"))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    rig.set_view(ow_view(100, seq=2, subtitles=(groan(),), f3=f3()))  # an ambient groan while sealing
    await asyncio.wait_for(task, 5)
    assert not rig.events(PauseStarted)
    assert [e.status for e in rig.events(SkillFinished) if e.skill == "survival.seal_in"] == ["succeeded"]
    q = rig.events(ThreatAdvisoryQueued)[-1]
    assert q.paused is False and q.cancelled is False
    assert any(a.skill == "survival.threat_response" for a in rig.supervisor.actions.pending())


async def test_follow_up_fight_is_offered_next_and_its_fallback_when_a_gate_removes_it():
    def assess(ctx):
        ctx.bus.publish(
            ThreatAssessed(
                skill="survival.threat_response",
                row="T13",
                act="fight",
                mob_class="zombie",
                follow_up_skill="survival.fight_threat",
                follow_up_params={"target_cls": "zombie", "approach": "hold"},
                fallback_skill="survival.threat_response",
                fallback_params={"forbid_fight": True, "force_seal": True},
            )
        )
        return Outcome.succeeded(ctx.call, [evidence()])

    tr = threat_skill(assess)
    fight = ScriptedSkill(FIGHT_THREAT.spec)
    # lava behind the player (known hazards): gate.lava.no_fight_with_lava_behind removes melee
    lava = (hazard(HazardKind.LAVA, 1.5, yaw=180.0),)
    rig = build_executive(tr, fight, other(), view=ow_view(0, subtitles=(groan(),), f3=f3(), hazards=lava, hud=HudState(health=20, hunger=20)))
    rep = await rig.executive.step()
    assert rep.call.skill == "survival.threat_response"
    assert any(a.skill == "survival.fight_threat" and a.on_blocked is not None for a in rig.supervisor.actions.pending())
    rig.set_view(ow_view(40, seq=2, f3=f3(), hazards=lava, hud=HudState(health=20, hunger=20)))
    rep2 = await rig.executive.step()
    assert "survival.fight_threat" not in rep2.option_set.offered_names()
    assert rep2.call.skill == "survival.threat_response" and rep2.call.params.get("force_seal") is True
    assert any(e.reason == "advisory_blocked" for e in rig.events(ForcedActionDropped))
    assert fight.runs == []


async def test_follow_up_fight_runs_when_no_gate_blocks_it():
    def assess(ctx):
        ctx.bus.publish(ThreatAssessed(skill="survival.threat_response", row="T13", act="fight", mob_class="zombie", follow_up_skill="survival.fight_threat", follow_up_params={"target_cls": "zombie"}))
        return Outcome.succeeded(ctx.call, [evidence()])

    tr = threat_skill(assess)
    fight = ScriptedSkill(FIGHT_THREAT.spec)
    clear = ow_view(0, subtitles=(groan(),), f3=f3(), hazards=(), hud=HudState(health=20, hunger=20))
    rig = build_executive(tr, fight, other(), view=clear)
    await rig.executive.step()
    rig.set_view(ow_view(40, seq=2, f3=f3(), hazards=(), hud=HudState(health=20, hunger=20)))
    rep = await rig.executive.step()
    assert rep.call.skill == "survival.fight_threat" and rep.call.params["target_cls"] == "zombie"


async def test_resolved_threat_opens_a_quiet_window():
    def assess(ctx):
        ctx.bus.publish(ThreatAssessed(skill="survival.threat_response", row="T15", act="nothing", mob_class="zombie", resolved=True, quiet_classes=("zombie",)))
        return Outcome.succeeded(ctx.call, [evidence()])

    tr = threat_skill(assess)
    rig = build_executive(tr, other(), view=ow_view(0, subtitles=(groan(),), f3=f3()))
    await rig.executive.step()
    sup = rig.events(AlarmSuppressed)
    assert sup and sup[-1].target == "zombie" and sup[-1].until_tick >= 30 * 20
    # a groan 20 s later (past the 15 s refire) stays quiet inside the 30 s window
    rig.set_view(ow_view(20 * 20, seq=2, subtitles=(groan(),), f3=f3()))
    rep = await rig.executive.step()
    assert rep.alarms == []


async def test_realtime_tier_runs_threat_response_as_the_reflex():
    reflex = other("reflex.retreat_and_eat")
    tr = threat_skill()
    rig = build_executive(reflex, tr, other(), tier=TimingTier.REALTIME, view=ow_view(0, subtitles=(groan(),), f3=f3()))
    await rig.executive.step()
    assert rig.events(AlarmRaised)[-1].action == "reflex.retreat_and_eat"  # the alarm's data is unchanged
    assert not rig.events(PauseStarted)
    assert ("survival.threat_response", Issuer.REFLEX) in started(rig)  # run at once under a REFLEX lease
    assert reflex.runs == []  # a scripted back-away in a tunnel only trades hits
    assert tr.runs[0].call.params["mode"] == "realtime"


async def test_realtime_tier_without_direct_threat_runs_the_reflex_then_offers_threat_response():
    from rsg.supervisor import ExecutiveConfig, SupervisorConfig

    reflex = other("reflex.retreat_and_eat")
    tr = threat_skill()
    cfg = SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005, realtime_threat_direct=False))
    rig = build_executive(reflex, tr, other(), tier=TimingTier.REALTIME, view=ow_view(0, subtitles=(groan(),), f3=f3()), config=cfg)
    rep = await rig.executive.step()
    assert ("reflex.retreat_and_eat", Issuer.REFLEX) in started(rig)
    assert rep.call is not None and rep.call.skill == "survival.threat_response" and rep.call.params["mode"] == "realtime"


async def test_monitor_alarm_mid_task_decides_on_the_alarm_frame_not_the_occluded_pause():
    """Production path: the monitor raises the alarm while a task runs, pauses (the Esc menu then
    occludes every capture: no F3, no dimension) and cancels the task. The decision is made on the
    frame that raised the alarm: an unknown dimension would fail the End's first-perch gate closed
    and remove the threat response (it did, in every Overworld threat scenario)."""
    gate = asyncio.Event()
    rig_box = {}

    async def work(ctx):
        gate.set()
        for _ in range(200):
            if ctx.cancel.cancelled:
                break
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.003)
            if rig_box["h"].clock.paused:
                # the pause menu is up: the capture shows nothing of the world
                rig_box["rig"].set_view(sup_view(60, seq=3))
        return Outcome.succeeded(ctx.call, [evidence()])

    tr = threat_skill()
    task_skill = other("overworld.craft_kit", work)
    rig = build_executive(task_skill, tr, view=ow_view(0, f3=f3(), hud=HudState(health=20, hunger=20)))
    rig_box.update(rig=rig, h=rig.harness)
    from rsg.supervisor import ActionSource, ForcedAction

    rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="test", skill="overworld.craft_kit"))
    run = asyncio.create_task(rig.executive.run(max_steps=2))
    await asyncio.wait_for(gate.wait(), 2)
    rig.set_view(ow_view(40, seq=2, subtitles=(groan(direction=SubtitleDirection.LEFT),), f3=f3(yaw=30.0), hud=HudState(health=20, hunger=20)))
    await asyncio.wait_for(run, 5)
    assert [e.reason for e in rig.events(PauseStarted)][:1] == ["alarm"]
    assert rig.events(ThreatAdvisoryQueued)[0].cancelled is True  # the task was cancelled for it
    assert tr.runs, f"threat response not run; dropped: {[(e.skill, e.reason) for e in rig.events(ForcedActionDropped)]}"
    cue = tr.runs[0].call.params["cues"][0]
    assert cue["mob_class"] == "zombie" and cue["arrow"] == "left" and cue["yaw"] == 30.0
    assert not [e for e in rig.events(ForcedActionDropped) if e.skill == "survival.threat_response"]


async def test_a_fresh_follow_up_fight_absorbs_more_of_its_mobs_hits():
    """The threat response handed on a fight: the zombie's next hit or sighting is what it decided on.
    It neither pauses nor queues a new threat response over the fight (which would cost the decision's
    ticks again under the zombie's hits and drop the fight); a hit by another class still does."""

    def assess(ctx):
        ctx.bus.publish(ThreatAssessed(skill="survival.threat_response", row="T13", act="fight", mob_class="zombie", follow_up_skill="survival.fight_threat", follow_up_params={"target_cls": "zombie"}))
        return Outcome.succeeded(ctx.call, [evidence()])

    tr = threat_skill(assess)
    fight = ScriptedSkill(FIGHT_THREAT.spec)
    hud = HudState(health=20, hunger=20)
    rig = build_executive(tr, fight, other(), view=ow_view(0, subtitles=(groan(),), f3=f3(), hazards=(), hud=hud))
    await rig.executive.step()
    pauses = len(rig.events(PauseStarted))
    # 13 ticks later: hit again (2.5 HP) and the zombie in view
    rig.set_view(ow_view(13, seq=2, f3=f3(), hazards=(), hud=HudState(health=17.5, hunger=20)))
    rep = await rig.executive.step()
    assert "alarm.hit_taken" in ids(rep.alarms)
    assert rep.call.skill == "survival.fight_threat"
    assert len(rig.events(PauseStarted)) == pauses
    q = rig.events(ThreatAdvisoryQueued)[-1]
    assert q.absorbed is True and q.skill == "survival.fight_threat" and "alarm.hit_taken" in q.alarm_ids

    # another class while the fight is queued: a new threat response (the fight is not absorbed into it)
    rig2 = build_executive(threat_skill(assess), ScriptedSkill(FIGHT_THREAT.spec), other(), view=ow_view(0, subtitles=(groan(),), f3=f3(), hazards=(), hud=hud))
    await rig2.executive.step()
    rig2.set_view(ow_view(13, seq=2, subtitles=(groan("entity.skeleton.shoot", text="Skeleton shoots"),), f3=f3(), hazards=(), hud=hud))
    rep2 = await rig2.executive.step()
    assert rep2.call.skill == "survival.threat_response"
    assert not any(getattr(e, "absorbed", False) for e in rig2.events(ThreatAdvisoryQueued))


# --- the arbiters see the threat option first ----------------------------------------------------------------------


def _coded():
    from rsg.arbiter import CodedScheduler
    from rsg.supervisor.testing import default_facts

    return CodedScheduler(facts=default_facts())


def test_coded_forced_tier_puts_the_alarm_response_first():
    from rsg.arbiter.testing import arbiter_view, offer, option_set

    arb = _coded()
    view = arbiter_view()
    # equal forced scores: the alphabetical tie-break would pick survival.eat
    os_ = option_set(offer("survival.eat", 100.0), offer("survival.threat_response", 100.0, params={"cues": []}), offer("reflex.retreat_and_eat", 100.0))
    assert arb.decide_sync(view, None, os_).call.skill == "survival.threat_response"
    # a hazard reflex (fire) still comes before it
    os2 = option_set(offer("survival.threat_response", 100.0), offer("reflex.extinguish", 100.0))
    assert arb.decide_sync(view, None, os2).call.skill == "reflex.extinguish"


def test_coded_safety_rule_takes_the_threat_response_on_an_attack_line():
    from rsg.arbiter.testing import arbiter_view, offer, option_set

    arb = _coded()
    shoot = Subtitle(text="Skeleton shoots", key="entity.skeleton.shoot", age_s=0.3)
    view = arbiter_view(subtitles=[shoot])
    os_ = option_set(offer("overworld.craft_kit", 5.0), offer("survival.threat_response", 1.0))
    d = arb.decide_sync(view, None, os_)
    assert d.call.skill == "survival.threat_response" and "safety.threat" in d.rationale
    stale = arbiter_view(subtitles=[shoot.model_copy(update={"age_s": 2.5})])
    assert arb.decide_sync(stale, None, os_).call.skill == "overworld.craft_kit"
    groan_view = arbiter_view(subtitles=[groan()])  # presence lines are the alarm's business, not a safety rule
    assert arb.decide_sync(groan_view, None, os_).call.skill == "overworld.craft_kit"


def test_text_state_labels_the_alarm_option():
    from rsg.arbiter.testing import offer
    from rsg.arbiter.text_state import TextStateRenderer

    o = offer("survival.threat_response", 100.0, params={"cues": [{"alarm_id": "alarm.hostile.zombie_groans", "mob_class": "zombie", "arrow": "left"}]})
    text = TextStateRenderer().criterion(o, None)
    assert "ALARM alarm.hostile.zombie_groans zombie arrow left" in text and "safety" in text


async def test_low_health_is_never_absorbed_by_a_queued_fight():
    """A queued fight absorbs its own mob's further hits, but low health changes the decision."""

    def assess(ctx):
        ctx.bus.publish(ThreatAssessed(skill="survival.threat_response", row="T13", act="fight", mob_class="zombie", follow_up_skill="survival.fight_threat", follow_up_params={"target_cls": "zombie"}))
        return Outcome.succeeded(ctx.call, [evidence()])

    rig = build_executive(threat_skill(assess), ScriptedSkill(FIGHT_THREAT.spec), other(), view=ow_view(0, subtitles=(groan(),), f3=f3(), hazards=(), hud=HudState(health=12, hunger=20)))
    await rig.executive.step()
    rig.set_view(ow_view(13, seq=2, f3=f3(), hazards=(), hud=HudState(health=9, hunger=20)))
    rep = await rig.executive.step()
    assert "alarm.low_health" in ids(rep.alarms)
    assert rep.call.skill == "survival.threat_response"
    assert not any(e.absorbed for e in rig.events(ThreatAdvisoryQueued))


async def test_a_health_drop_with_a_non_mob_cause_is_not_a_threat_alarm():
    """Burning: the drop is the fire's (its own alarm answers it); no threat response, no look-around."""
    from rsg.core.observation import EffectReading

    tr = threat_skill()
    rig = build_executive(tr, other(), view=ow_view(0, f3=f3(), hud=HudState(health=20, hunger=20)))
    await rig.executive.step()
    rig.set_view(ow_view(10, seq=2, f3=f3(), hud=HudState(health=17, hunger=20, on_fire=True)))
    rep = await rig.executive.step()
    assert "alarm.hit_taken" in ids(rep.alarms)
    assert tr.runs == []
    assert any(e.explained for e in rig.events(ThreatAdvisoryQueued))
    # poison too
    tr2 = threat_skill()
    rig2 = build_executive(tr2, other(), view=ow_view(0, f3=f3(), hud=HudState(health=20, hunger=20)))
    await rig2.executive.step()
    rig2.set_view(ow_view(10, seq=2, f3=f3(), hud=HudState(health=17, hunger=20, effects=(EffectReading(effect="minecraft:poison"),))))
    await rig2.executive.step()
    assert tr2.runs == []


async def test_realtime_hazard_reflex_preempts_a_running_threat_reflex():
    """Realtime tier: the threat response runs as the reflex; lava in view then cancels it and the lava
    reflex runs (it used to wait behind the threat response for its whole run)."""
    gate = asyncio.Event()
    seen = {}
    tr = threat_skill(_long_run(gate, 200, seen))
    lava_reflex = other("reflex.lava_ledge_guard")
    rig = build_executive(tr, lava_reflex, other(), tier=TimingTier.REALTIME, view=ow_view(0, subtitles=(groan(),), f3=f3(), hud=HudState(health=20, hunger=20)))
    task = asyncio.create_task(rig.executive.run(max_steps=3))
    await asyncio.wait_for(gate.wait(), 2)
    rig.set_view(ow_view(40, seq=2, f3=f3(), hazards=(hazard(HazardKind.LAVA, 1.0, yaw=0.0),), hud=HudState(health=20, hunger=20)))
    await asyncio.wait_for(task, 5)
    assert seen["survival.threat_response"] == [True]  # cancelled
    assert ("reflex.lava_ledge_guard", Issuer.REFLEX) in started(rig)


async def test_damage_on_the_landing_frame_of_a_fall_is_explained_not_a_mob():
    """Live S1b 2026-10-07: a 6-block fall (y 72 -> 66, 3 HP); alarm.hit_taken fired on the frame that
    showed the landing, before the descent tracker recorded it (that needs one more sample), so the
    hit was read as an unseen mob and survival.threat_response ran three 120 s timeouts."""
    tr = threat_skill()
    rig = build_executive(tr, other(), view=ow_view(0, hud=HudState(health=20, hunger=20), f3=f3(pos=(10.5, 72.0, -3.5))))
    await rig.executive.step()
    rig.set_view(ow_view(4, seq=2, hud=HudState(health=20, hunger=20), f3=f3(pos=(10.5, 70.0, -3.5))))
    await rig.executive.step()
    rig.set_view(ow_view(8, seq=3, hud=HudState(health=17, hunger=20), f3=f3(pos=(10.5, 66.0, -3.5))))
    rep = await rig.executive.step()
    assert "alarm.hit_taken" in ids(rep.alarms)
    q = [e for e in rig.events(ThreatAdvisoryQueued) if "alarm.hit_taken" in e.alarm_ids]
    assert q and q[-1].explained and "landing" in q[-1].explained
    assert rep.call is None or rep.call.skill != "survival.threat_response"
