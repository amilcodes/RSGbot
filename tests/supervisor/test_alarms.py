"""Alarm watchdog: triggers on danger evidence, thresholds from the risk policy in force, actions by tier."""

import pytest

from rsg.core.catalogs import load_alarms
from rsg.core.directive import RiskPolicy, RiskPolicyUpdate
from rsg.core.events import AlarmRaised, EventBus, MemorySink
from rsg.core.observation import (
    Detection,
    F3Readout,
    HazardKind,
    HazardObservation,
    HudState,
    Subtitle,
    SubtitleDirection,
)
from rsg.core.ruleset import TimingTier
from rsg.core.units import Vec3
from rsg.supervisor import AlarmWatchdog, resolve_risk_params
from rsg.supervisor.testing import make_directive, make_supervisor, sup_view


def wd(tier=TimingTier.PAUSE, policy=None):
    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    pol = policy or RiskPolicy()
    return AlarmWatchdog(tier, bus, risk=lambda: pol), sink


def ids(hits):
    return [h.alarm_id for h in hits]


def test_every_alarm_kind_has_an_evaluator_and_risk_fields_resolve():
    w, _ = wd()
    for a in load_alarms().alarms:
        resolve_risk_params(a.trigger.params, RiskPolicy())
    assert len(w.table.alarms) == len(load_alarms().alarms)
    with pytest.raises(ValueError):
        resolve_risk_params({"risk_field_hp": "no_such_field"}, RiskPolicy())


def test_health_drop_within_the_window():
    w, sink = wd()
    assert w.check(sup_view(0, hud=HudState(health=20, hunger=20))) == []
    hits = w.check(sup_view(10, hud=HudState(health=15.5, hunger=20)))
    assert ids(hits) == ["alarm.health_drop", "alarm.hit_taken"]  # a 4.5 drop is also more than one hit
    assert hits[0].action == "pause"
    assert [e.alarm_id for e in sink.events[-2:]] == ["alarm.health_drop", "alarm.hit_taken"]


def test_one_mob_hit_is_a_hit_alarm_not_a_drop_alarm():
    """An Easy zombie hit (2.5) is under the 4-HP drop alarm but trips alarm.hit_taken (2 within 1 s)."""
    w, _ = wd()
    assert w.check(sup_view(0, hud=HudState(health=20, hunger=20))) == []
    assert ids(w.check(sup_view(10, seq=2, hud=HudState(health=17.5, hunger=20)))) == ["alarm.hit_taken"]
    w2, _ = wd()
    w2.check(sup_view(0, hud=HudState(health=20, hunger=20)))
    assert w2.check(sup_view(10, seq=2, hud=HudState(health=19, hunger=20))) == []  # a 1-HP tick (starving, a cactus) is not


def test_slow_health_loss_is_not_a_drop_alarm():
    w, _ = wd()
    for t, h in ((0, 20), (30, 18), (60, 16), (90, 14)):
        hits = w.check(sup_view(t, hud=HudState(health=h, hunger=20)))
        assert "alarm.health_drop" not in ids(hits)


def test_low_health_threshold_follows_the_policy_in_force():
    sup, _bus, sink = make_supervisor()
    v = sup_view(0, hud=HudState(health=11, hunger=20))
    assert "alarm.low_health" not in ids(sup.watchdog.check(v))
    sup.directives.submit(make_directive(sup, risk_policy=RiskPolicyUpdate(retreat_health_hp=12)))
    assert "alarm.low_health" in ids(sup.watchdog.check(sup_view(100, hud=HudState(health=11, hunger=20))))


def test_subtitle_alarm_fresh_lines_only():
    w, _ = wd()
    old = Subtitle(text="Creeper hisses", key="subtitles.entity.creeper.primed", direction=SubtitleDirection.LEFT, age_s=2.5)
    assert w.check(sup_view(0, subtitles=(old,))) == []
    fresh = Subtitle(text="Creeper hisses", key="entity.creeper.primed", direction=SubtitleDirection.LEFT, age_s=0.2)
    assert ids(w.check(sup_view(20, subtitles=(fresh,)))) == ["alarm.creeper_hiss"]
    # refire guard: the same subtitle a moment later does not alarm again
    assert w.check(sup_view(30, subtitles=(fresh,))) == []
    assert ids(w.check(sup_view(20 + 3 * 20, subtitles=(fresh,)))) == ["alarm.creeper_hiss"]


def test_lava_margin_from_policy():
    w, _ = wd()
    near = HazardObservation(kind=HazardKind.LAVA, distance_est=1.5, confidence=0.4)  # danger counts at any confidence
    assert ids(w.check(sup_view(0, hazards=(near,)))) == ["alarm.lava_in_view"]
    w2, _ = wd(policy=RiskPolicy(lava_avoid_margin_blocks=4.0))
    mid = HazardObservation(kind=HazardKind.LAVA, distance_est=3.5, confidence=0.9)
    assert ids(w2.check(sup_view(0, hazards=(mid,)))) == ["alarm.lava_in_view"]
    w3, _ = wd()
    assert w3.check(sup_view(0, hazards=(mid,))) == []
    det = Detection(cls="hazard.lava", distance_est=1.0, confidence=0.5)
    assert ids(w3.check(sup_view(100, detections=(det,)))) == ["alarm.lava_in_view"]


def test_fire_overlay_air_and_breath():
    w, _ = wd()
    assert ids(w.check(sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))) == ["alarm.on_fire"]
    assert ids(w.check(sup_view(0, seq=2, hud=HudState(health=20, hunger=20, air=3)))) == ["alarm.low_air"]
    breath = Detection(cls="hazard.dragon_breath", distance_est=0.5, confidence=0.6)
    assert ids(w.check(sup_view(0, seq=3, detections=(breath,)))) == ["alarm.dragon_breath"]


def test_falling():
    w, _ = wd()
    hits = []
    for t, y in enumerate((80.0, 80.0, 79.0, 77.5, 75.5, 73.0)):
        hits += w.check(sup_view(t, f3=F3Readout(xyz=Vec3(0, y, 0))))
    assert "alarm.falling" in ids(hits)
    w2, _ = wd()
    hits = []
    for t, y in enumerate((80.0, 79.0, 79.0, 79.0, 78.0, 78.0, 78.0, 77.0)):  # stair steps: lands between
        hits += w2.check(sup_view(t, f3=F3Readout(xyz=Vec3(0, y, 0))))
    assert "alarm.falling" not in ids(hits)
    w3, _ = wd()
    hits = []
    for t, y in enumerate((80.0, 76.0, 70.0, 60.0)):
        hits += w3.check(sup_view(t, f3=F3Readout(xyz=Vec3(0, y, 0)), hud=HudState(mounted=True)))
    assert "alarm.falling" not in ids(hits)  # a planned boat descent


def test_unknown_readings_never_alarm():
    w, _ = wd()
    assert w.check(sup_view(0)) == []


def test_actions_differ_by_tier():
    pause, _ = wd(TimingTier.PAUSE)
    real, sink = wd(TimingTier.REALTIME)
    v = sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True))
    assert [h.action for h in pause.check(v)] == ["pause"]
    hits = real.check(v)
    assert [h.action for h in hits] == ["reflex.extinguish"]
    assert [e.action for e in sink.events if isinstance(e, AlarmRaised)] == ["reflex.extinguish"]


def test_same_frame_twice_is_evaluated_once():
    w, sink = wd()
    v = sup_view(0, hud=HudState(health=20, hunger=20))
    w.check(v)
    w.check(v)
    assert len(w._health) == 1  # one health sample, not two
    drop = sup_view(10, seq=2, hud=HudState(health=15, hunger=20))
    assert ids(w.check(drop)) == ["alarm.health_drop", "alarm.hit_taken"] and w.check(drop) == []


def _table_with(trigger_kind, params):
    from rsg.core.supervision import AlarmTable

    base = load_alarms()
    a = base.alarms[0].model_copy(update={"id": "alarm.test", "trigger": base.alarms[0].trigger.model_copy(update={"kind": trigger_kind, "params": params})})
    return base.model_copy(update={"alarms": (a,) if isinstance(base.alarms, tuple) else [a]})


@pytest.mark.parametrize(
    "kind,params",
    [
        ("health_below", {"risk_field_hp": "no_such_policy_field"}),
        ("health_drop", {"hp": 4}),  # window missing
        ("overlay", {"overlay": "in_honey"}),
        ("hazard", {"hazard": "lava"}),  # blocks missing
        ("hazard", {"hazard": "acid", "blocks": 2}),
        ("air_below", {"bubbles": "few"}),
        ("detection", {"blocks": 1}),
    ],
)
def test_misconfigured_alarms_fail_loudly_at_construction(kind, params):
    with pytest.raises(ValueError, match="alarm.test"):
        AlarmWatchdog(TimingTier.PAUSE, EventBus(), table=_table_with(kind, params))


def test_runtime_evaluator_error_is_reported_once():
    from rsg.supervisor.events import ExecutiveError

    w, sink = wd()

    def boom(view, p, tick):
        raise RuntimeError("detector payload malformed")

    w._evaluators["overlay"] = boom
    w.check(sup_view(0, hud=HudState(health=20, hunger=20, on_fire=True)))
    w.check(sup_view(20, seq=2, hud=HudState(health=20, hunger=20, on_fire=True)))
    errs = [e for e in sink.events if isinstance(e, ExecutiveError)]
    assert [e.step for e in errs] == ["alarm.alarm.on_fire"]
