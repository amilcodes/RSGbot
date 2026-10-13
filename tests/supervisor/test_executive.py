"""The executive loop: forced actions, arbiter fallback, alarms by tier, reflex preemption, terminal statuses."""

import asyncio

from rsg.core.arbiter import ArbiterDecision, ArbiterKind, ArbiterStatus
from rsg.core.availability import Availability, HealthReport
from rsg.core.bodylock import Priority
from rsg.core.events import (
    AlarmRaised,
    NotConfiguredEncountered,
    OptionSetOffered,
    PauseEnded,
    PauseStarted,
    SkillFinished,
    SkillStarted,
)
from rsg.core.knowledge import PhaseId
from rsg.core.observation import DeathCause, DeathInfo, HudState, ScreenState, ScreenType
from rsg.core.outcome import Issuer, Outcome, SkillCall
from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import TimingTier
from rsg.supervisor import ActionSource, ForcedAction
from rsg.supervisor.events import ForcedActionDropped, ForcedOverride, OptionsRestricted, ReflexUnavailable, RespawnClicked
from rsg.supervisor.testing import ScriptedSkill, build_executive, evidence, failing, inventory, make_spec, sup_view


class StubArbiter:
    """A decision model stand-in: always picks ``pick`` (or reports UNAVAILABLE)."""

    def __init__(self, pick: str | None = None, *, status=ArbiterStatus.OK, kind=ArbiterKind.JEV_HOSTED):
        self.pick = pick
        self.status = status
        self.kind = kind
        self.calls = 0

    async def choose(self, view, directive, options):
        self.calls += 1
        if self.status is not ArbiterStatus.OK or self.pick is None:
            return ArbiterDecision(status=ArbiterStatus.UNAVAILABLE, arbiter=self.kind)
        call = SkillCall(skill=self.pick, tick_budget=100, issued_by=Issuer.ARBITER, stage_epoch=options.stage_epoch)
        return ArbiterDecision(status=ArbiterStatus.OK, arbiter=self.kind, call=call, chosen=self.pick)

    def availability(self):
        return HealthReport(component="stub", availability=Availability.AVAILABLE)


def skill(name, fn=None, **kw):
    return ScriptedSkill(make_spec(name, **{k: v for k, v in kw.items() if k in ("tags", "milestones", "phases")}), fn, **{k: v for k, v in kw.items() if k in ("provenance", "hold_ticks")})


def started(rig):
    return [(e.skill, e.issued_by) for e in rig.events(SkillStarted)]


async def test_discretionary_choice_runs_and_logs_the_option_set():
    wander = skill("overworld.craft_kit")
    rig = build_executive(wander)
    rep = await rig.executive.step()
    assert rep.call.skill == "overworld.craft_kit" and rep.outcome.status.value == "succeeded"
    assert rig.events(OptionSetOffered)
    assert started(rig) == [("overworld.craft_kit", "arbiter")]


async def test_forced_action_runs_first_and_completes():
    a, eat = skill("overworld.craft_kit"), skill("survival.eat")
    rig = build_executive(a, eat)
    act = rig.supervisor.actions.push(ForcedAction(source=ActionSource.INVARIANT, source_id="INV-E", skill="survival.eat"))
    rep = await rig.executive.step()
    assert rep.call.skill == "survival.eat" and rep.forced.action_id == act.action_id
    assert rig.supervisor.actions.pending() == []


async def test_arbiter_choice_is_overridden_by_an_offered_forced_action():
    a, eat = skill("overworld.craft_kit"), skill("survival.eat")
    rig = build_executive(a, eat, arbiter=StubArbiter("overworld.craft_kit"))
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="ow.dusk", skill="survival.eat"))
    rep = await rig.executive.step()
    assert rep.overridden and rep.call.skill == "survival.eat" and rep.call.issued_by is Issuer.SUPERVISOR
    ov = rig.events(ForcedOverride)[-1]
    assert ov.forced_skill == "survival.eat" and ov.arbiter_choice == "overworld.craft_kit"


async def test_unavailable_arbiter_falls_back_to_the_coded_scheduler():
    a = skill("overworld.craft_kit")
    model = StubArbiter(status=ArbiterStatus.UNAVAILABLE)
    rig = build_executive(a, arbiter=model)
    rep = await rig.executive.step()
    assert model.calls == 1 and rep.call is not None and rep.call.skill == "overworld.craft_kit"
    assert rep.decision.arbiter is ArbiterKind.CODED


async def test_no_arbiter_at_all_never_fabricates_and_ends_not_configured():
    a = skill("overworld.craft_kit")
    rig = build_executive(a, arbiter=StubArbiter(status=ArbiterStatus.UNAVAILABLE), fallback_arbiter=None)
    res = await rig.executive.run(max_steps=20, monitor=False)
    assert res.outcome is AttemptOutcome.NOT_CONFIGURED
    assert a.runs == [] and rig.supervisor.milestones.snapshot().records == ()


async def test_no_skills_registered_is_not_configured_with_zero_milestones():
    rig = build_executive()
    res = await rig.executive.run(max_steps=20, monitor=False)
    assert res.outcome is AttemptOutcome.NOT_CONFIGURED and res.steps == rig.supervisor.config.executive.not_configured_after
    assert rig.supervisor.milestones.snapshot().records == ()


async def test_unregistered_forced_skill_is_dropped_and_reported():
    a = skill("overworld.craft_kit")
    rig = build_executive(a)
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="ow.dusk", skill="survival.sleep_or_seal_in"))
    rep = await rig.executive.step()
    assert rep.call.skill == "overworld.craft_kit"
    assert rig.events(ForcedActionDropped)[-1].reason == "skill_not_registered"
    assert any(e.component == "skill:survival.sleep_or_seal_in" for e in rig.events(NotConfiguredEncountered))


async def test_exclusive_action_withholds_the_other_options():
    a, bank = skill("nether.fortress_approach"), skill("survival.bank_objectives")
    rig = build_executive(a, bank, arbiter=StubArbiter("nether.fortress_approach"))
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.OPERATOR, source_id="test", skill="survival.bank_objectives", exclusive=True))
    rep = await rig.executive.step()
    assert rep.option_set.offered_names() == ["survival.bank_objectives"]
    assert rig.events(OptionsRestricted)[-1].removed == [("nether.fortress_approach", "supervisor.exclusive")]
    assert rep.call.skill == "survival.bank_objectives"


async def test_failed_forced_action_is_retried_then_dropped():
    bad = skill("survival.eat", failing())
    rig = build_executive(bad)
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.INVARIANT, source_id="INV-E", skill="survival.eat"))
    for _ in range(3):
        await rig.executive.step()
    assert rig.events(ForcedActionDropped)[-1].reason == "attempts_exhausted"


async def test_looping_call_is_withheld_after_three_failures():
    loop = skill("overworld.mine_iron", failing())
    other = skill("overworld.craft_kit")
    rig = build_executive(loop, other, arbiter=StubArbiter("overworld.mine_iron"), fallback_arbiter="coded")
    for _ in range(3):
        await rig.executive.step()
    rep = await rig.executive.step()
    assert ("overworld.mine_iron", "supervisor.loop_cooldown") in rep.option_set.removed
    assert rep.call.skill == "overworld.craft_kit"  # the model's pick was withheld, the coded fallback chose


async def test_pause_tier_alarm_pauses_decides_frozen_then_resumes():
    reflex = skill("reflex.extinguish")
    other = skill("overworld.craft_kit")
    rig = build_executive(reflex, other, view=sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))
    rep = await rig.executive.step()
    assert [h.alarm_id for h in rep.alarms] == ["alarm.on_fire"]
    assert rig.events(PauseStarted)[0].reason == "alarm"
    assert rig.events(PauseEnded)
    names = rig.actuator.names()
    assert names.index("pause") < names.index("resume")
    assert rep.call.skill == "reflex.extinguish"  # offered, and the coded scheduler chose it with the world frozen
    assert not rig.harness.clock.paused  # resumed before the call ran
    assert not rig.events(ForcedOverride)


async def test_pause_tier_alarm_respects_the_arbiters_choice():
    reflex = skill("reflex.extinguish")
    other = skill("overworld.craft_kit")
    rig = build_executive(reflex, other, arbiter=StubArbiter("overworld.craft_kit"), view=sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))
    rep = await rig.executive.step()
    assert "reflex.extinguish" in rep.option_set.offered_names()  # offered ...
    assert rep.call.skill == "overworld.craft_kit" and not rep.overridden  # ... never forced
    assert not rig.events(ForcedOverride) and reflex.runs == []
    assert rig.events(ForcedActionDropped)[-1].reason == "advisory_declined"
    assert rig.supervisor.actions.pending() == []
    assert rig.events(PauseStarted)[0].reason == "alarm" and not rig.harness.clock.paused


async def test_pause_tier_never_offers_the_water_bucket_clutch():
    from rsg.supervisor.alarms import AlarmHit

    clutch = skill("reflex.water_bucket_save")
    other = skill("overworld.craft_kit")
    rig = build_executive(clutch, other)
    spec = next(a for a in rig.supervisor.watchdog.table.alarms if a.id == "alarm.falling")
    await rig.executive._alarm(AlarmHit(alarm=spec, action="pause", detail="falling 5 blocks", tick=0), sup_view(0), inline=True)
    assert rig.harness.clock.paused  # the world is frozen for the decision ...
    assert not [a for a in rig.supervisor.actions.pending() if a.skill == "reflex.water_bucket_save"]
    rep = await rig.executive.step()
    assert "reflex.water_bucket_save" not in rep.option_set.offered_names() or rep.call.skill != "reflex.water_bucket_save"
    assert clutch.runs == []


async def test_no_alarm_pause_on_the_death_screen():
    a = skill("overworld.craft_kit")
    dead = dict(death=DeathInfo(dead=True, cause=DeathCause.MOB), screen=ScreenState(screen=ScreenType.DEATH), hud=HudState(health=0, hunger=5))
    rig = build_executive(a, view=sup_view(0, **dead))
    r1 = await rig.executive.step()
    rig.set_view(sup_view(20, seq=2, **dead))
    r2 = await rig.executive.step()
    assert r1.alarms == [] and r2.alarms == [] and not rig.events(AlarmRaised)
    assert "pause" not in rig.actuator.names() and not rig.harness.clock.paused
    assert r2.respawn_clicked and ("click_widget", ("death.respawn",)) in rig.actuator.calls
    assert not [x for x in rig.supervisor.actions.pending() if x.source is ActionSource.ALARM]


async def test_failed_resume_never_runs_a_skill_while_paused():
    from rsg.core.errors import Unavailable
    from rsg.supervisor.events import ExecutiveError

    reflex = skill("reflex.extinguish")
    other = skill("overworld.craft_kit")
    rig = build_executive(reflex, other, view=sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))

    async def broken_resume():
        raise Unavailable("resume could not be confirmed from the frame")

    rig.harness.pause.resume = broken_resume
    rep = await rig.executive.step()
    assert rig.harness.clock.paused
    assert rep.call is None and rep.idle_reason == "world paused (resume not confirmed)"
    assert reflex.runs == [] and other.runs == []
    assert any(e.step == "execute.resume" for e in rig.events(ExecutiveError))
    # the next cycles keep refusing to act on a paused world and end NOT_CONFIGURED
    res = await rig.executive.run(max_steps=10, monitor=False)
    assert other.runs == [] and res.outcome is AttemptOutcome.NOT_CONFIGURED


async def test_raising_arbiter_without_a_fallback_ends_not_configured():
    class Raising(StubArbiter):
        async def choose(self, view, directive, options):
            self.calls += 1
            raise RuntimeError("model client crashed")

    a = skill("overworld.craft_kit")
    arb = Raising("overworld.craft_kit")
    rig = build_executive(a, arbiter=arb, fallback_arbiter=None)
    res = await rig.executive.run(max_steps=20, monitor=False)
    assert res.outcome is AttemptOutcome.NOT_CONFIGURED and a.runs == []
    rig2 = build_executive(skill("overworld.craft_kit"), arbiter=Raising("x"), fallback_arbiter=Raising("x"))
    rep = await rig2.executive.step()
    assert rep.idle_reason == "arbiter unavailable"


async def test_unregistered_preempting_skill_never_cancels_the_running_call():
    async def walk(ctx):
        for _ in range(40):
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.002)
        return Outcome.succeeded(ctx.call, [evidence()])

    slow = skill("overworld.travel_to", walk)
    rig = build_executive(slow, arbiter=StubArbiter("overworld.travel_to", kind=ArbiterKind.CODED), start_phase=PhaseId.STRONGHOLD)
    frames = {"endgame.portal_frames": {"visible": True, "filled": 1, "total": 12}}
    rig.set_view(sup_view(0, extras=frames, inventory_snapshot=inventory({"minecraft:ender_eye": 11})))
    for k in range(3):
        rig.set_view(sup_view(40 * (k + 1), seq=k + 2, extras=frames, inventory_snapshot=inventory({"minecraft:ender_eye": 11})))
        await rig.executive.run(max_steps=1)
    fin = [(e.skill, e.status) for e in rig.events(SkillFinished)]
    assert fin and all(st == "succeeded" for _s, st in fin)
    assert any(e.component == "skill:endgame.fill_frames_but_one" for e in rig.events(NotConfiguredEncountered))


async def test_alarm_pause_during_a_forced_call_costs_no_attempt_and_no_loop():
    gate = asyncio.Event()

    async def long_run(ctx):
        gate.set()
        while True:
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.005)

    slow = skill("overworld.travel_to", long_run)
    rig = build_executive(slow, arbiter=StubArbiter("overworld.travel_to", kind=ArbiterKind.CODED))
    act = rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="test", skill="overworld.travel_to"))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    rig.set_view(sup_view(40, seq=2, hud=HudState(health=20, hunger=20, on_fire=True)))
    await asyncio.wait_for(task, 5)
    fin = [e for e in rig.events(SkillFinished) if e.skill == "overworld.travel_to"]
    assert fin and fin[-1].status in ("failed", "cancelled")
    assert rig.events(PauseStarted)[0].reason == "alarm"
    pending = rig.supervisor.actions.get(act.action_id)
    assert pending is not None and pending.attempts == 0  # an alarm interruption is not a failed attempt
    assert rig.supervisor.loops._failures == {}


async def test_realtime_alarm_runs_the_reflex_without_pausing():
    reflex = skill("reflex.extinguish")
    rig = build_executive(reflex, tier=TimingTier.REALTIME, view=sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))
    rep = await rig.executive.step()
    assert rig.events(AlarmRaised)[-1].action == "reflex.extinguish"
    assert not rig.events(PauseStarted)
    assert ("reflex.extinguish", "reflex") in started(rig)
    assert rep.call is None or rep.call.issued_by is not Issuer.SUPERVISOR


async def test_realtime_unregistered_reflex_releases_keys():
    rig = build_executive(skill("overworld.craft_kit"), tier=TimingTier.REALTIME, view=sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))
    await rig.executive.step()
    assert rig.events(ReflexUnavailable)[-1].reflex == "reflex.extinguish"
    assert "release_all" in rig.actuator.names()


async def test_reflex_preempts_a_running_skill():
    gate = asyncio.Event()

    async def long_run(ctx):
        gate.set()
        while True:
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.005)

    slow = skill("overworld.travel_to", long_run)
    reflex = skill("reflex.creeper_evade")
    rig = build_executive(slow, reflex, tier=TimingTier.REALTIME, arbiter=StubArbiter("overworld.travel_to", kind=ArbiterKind.CODED))
    task = asyncio.create_task(rig.executive.run(max_steps=1))
    await asyncio.wait_for(gate.wait(), 2)
    from rsg.core.observation import Subtitle

    rig.set_view(sup_view(40, seq=2, subtitles=(Subtitle(text="Creeper hisses", key="subtitles.entity.creeper.primed", age_s=0.1),)))
    await asyncio.wait_for(task, 5)
    fin = {e.skill: e for e in rig.events(SkillFinished)}
    assert fin["overworld.travel_to"].status == "cancelled" and fin["overworld.travel_to"].reason == "core.preempted"
    assert fin["reflex.creeper_evade"].status == "succeeded"
    assert ("reflex.creeper_evade", "reflex") in started(rig)


async def test_preempting_invariant_cancels_the_running_call():
    gate = asyncio.Event()

    async def long_run(ctx):
        gate.set()
        while True:
            await ctx.body.wait_ticks(1)
            await asyncio.sleep(0.005)

    slow = skill("overworld.travel_to", long_run)
    fill = skill("endgame.fill_frames_but_one")
    rig = build_executive(slow, fill, arbiter=StubArbiter("overworld.travel_to", kind=ArbiterKind.CODED), start_phase=PhaseId.STRONGHOLD)
    task = asyncio.create_task(rig.executive.run(max_steps=2))
    await asyncio.wait_for(gate.wait(), 2)
    frames = {"endgame.portal_frames": {"visible": True, "filled": 1, "total": 12}}
    rig.set_view(sup_view(40, seq=2, extras=frames, inventory_snapshot=inventory({"minecraft:ender_eye": 11})))
    await asyncio.wait_for(task, 5)
    fin = [(e.skill, e.status, e.reason) for e in rig.events(SkillFinished)]
    assert ("overworld.travel_to", "cancelled", "supervisor.preempted") in fin
    assert ("endgame.fill_frames_but_one", "succeeded", "core.ok") in fin


async def test_slow_arbiter_decides_inside_a_think_pause():
    a = skill("overworld.craft_kit")
    rig = build_executive(a, arbiter=StubArbiter("overworld.craft_kit"))
    await rig.executive.step()
    assert [e.reason for e in rig.events(PauseStarted)] == ["think_arbiter"]
    names = rig.actuator.names()
    assert names.index("resume") < len(names) - 1  # the skill ran after the resume
    rig2 = build_executive(skill("overworld.craft_kit"))  # coded: no pause
    await rig2.executive.step()
    assert not rig2.events(PauseStarted)


async def test_death_screen_only_respawns():
    a = skill("overworld.craft_kit")
    dead = dict(death=DeathInfo(dead=True, cause=DeathCause.MOB), screen=ScreenState(screen=ScreenType.DEATH))
    rig = build_executive(a, view=sup_view(0, **dead))
    r1 = await rig.executive.step()
    rig.set_view(sup_view(20, seq=2, **dead))
    r2 = await rig.executive.step()
    assert r1.idle_reason == "dead" and r2.respawn_clicked
    assert ("click_widget", ("death.respawn",)) in rig.actuator.calls
    assert rig.events(RespawnClicked)[-1].ok
    assert a.runs == []


async def test_outcome_milestones_credited_through_the_executive():
    cast = skill("portal.cast", milestones=["portal.lit"])
    rig = build_executive(cast, start_phase=PhaseId.PORTAL)
    await rig.executive.step()
    assert rig.supervisor.milestones.reached("portal.lit")


async def test_completed_run_stops_the_loop():
    rig = build_executive(skill("endgame.exit_portal"), start_phase=PhaseId.DRAGON, view=sup_view(0, screen=ScreenState(screen=ScreenType.CREDITS)))
    res = await rig.executive.run(max_steps=5)
    assert res.outcome is AttemptOutcome.COMPLETED and res.steps == 1


async def test_reflex_priority_action_runs_under_a_reflex_lease():
    eat = skill("survival.eat")
    rig = build_executive(eat)
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.INVARIANT, source_id="INV-E", skill="survival.eat", priority=Priority.REFLEX, preempt=True))
    await rig.executive.step()
    from rsg.core.events import BodyLockChanged

    assert any(e.priority == int(Priority.REFLEX) for e in rig.events(BodyLockChanged) if e.owner)


def test_scripted_skill_default_outcome_carries_evidence():
    s = skill("x.y")
    call = SkillCall(skill="x.y", tick_budget=1, issued_by=Issuer.TEST, stage_epoch=0)
    out = Outcome.succeeded(call, [evidence()])
    assert out.evidence and s.spec.name == "x.y"


async def test_fight_is_preceded_by_a_top_up_when_hungry():
    fight = skill("nether.fortress_fight", tags=["combat"])
    eat = skill("survival.eat")
    from rsg.core.units import Dimension, Vec3

    clear = dict(dimension=Dimension.OVERWORLD, position=Vec3(0, 64, 0), hazards=[], detections=[])  # the gates allow a fight
    rig = build_executive(fight, eat, arbiter=StubArbiter("nether.fortress_fight", kind=ArbiterKind.CODED), view=sup_view(0, hud=HudState(health=20, hunger=16), **clear))
    rep = await rig.executive.step()
    assert "nether.fortress_fight" in rep.option_set.offered_names()
    assert rep.call.skill == "survival.eat" and rep.forced.source_id == "INV-E"
    rig.set_view(sup_view(20, seq=2, hud=HudState(health=20, hunger=20), **clear))
    rep = await rig.executive.step()
    assert rep.call.skill == "nether.fortress_fight"


async def test_pure_arm_alarm_never_pauses_or_cancels_and_offers_its_reflex():
    """Advisory control without interlocks (the "pure" arm): an alarm is advice. No pause, no cancel of the running
    call; the reflex is offered at the next decision (live S2_portal 2026-10-09: the lava-proximity alarm cancelled
    every portal skill at the pool it must cast from)."""
    from rsg.supervisor.alarms import AlarmHit

    reflex = skill("reflex.extinguish")
    other = skill("overworld.craft_kit")
    rig = build_executive(reflex, other, arbiter=StubArbiter("overworld.craft_kit"))
    ex = rig.executive
    ex.advisory_control = True
    ex.alarms_advise_only = True
    cancelled = []
    ex._cancel_running = lambda why: cancelled.append(why)
    spec = next(a for a in rig.supervisor.watchdog.table.alarms if a.id == "alarm.on_fire")
    await ex._alarm(AlarmHit(alarm=spec, action="pause", detail="on fire", tick=0), sup_view(0), inline=True)
    assert not rig.events(PauseStarted) and cancelled == [] and not rig.harness.clock.paused
    assert [a.skill for a in rig.supervisor.actions.pending()] == ["reflex.extinguish"]
    assert all(a.advisory for a in rig.supervisor.actions.pending())


async def test_pure_arm_threat_alarm_never_pauses_or_cancels():
    """Live 2026-10-13 06:23: alarm.low_health went through the threat path, which paused and cancelled the model's
    pillar out of a lava lake mid-jump. In the pure arm a damage / hostile alarm is advice too."""
    from rsg.supervisor.alarms import AlarmHit

    threat = skill("survival.threat_response")
    other = skill("overworld.craft_kit")
    rig = build_executive(threat, other, arbiter=StubArbiter("overworld.craft_kit"))
    ex = rig.executive
    ex.advisory_control = True
    ex.alarms_advise_only = True
    cancelled = []
    ex._cancel_running = lambda why: cancelled.append(why)
    spec = next(a for a in rig.supervisor.watchdog.table.alarms if a.id == "alarm.low_health")
    await ex._threat_alarm([AlarmHit(alarm=spec, action="pause", detail="health 7 < 10", tick=0)], "survival.threat_response", sup_view(0), inline=True)
    assert not rig.events(PauseStarted) and cancelled == [] and not rig.harness.clock.paused
