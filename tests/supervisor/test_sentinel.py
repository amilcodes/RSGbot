"""The danger sentinel's pure core (rsg.supervisor.sentinel): one test per trigger, the
debounce / hysteresis / cool-down rules, the reflex table's safety rules, the note, and the
per-update cost budget. Executive integration: tests/supervisor/test_sentinel_executive.py."""

import math
import time

import pytest

from rsg.core.catalogs import load_alarms
from rsg.core.directive import RiskPolicy
from rsg.core.items import ItemStack, SlotReading, SlotState
from rsg.core.observation import Detection, F3Readout, HazardKind, HazardObservation, HudState, ScreenState, ScreenType
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.supervisor import SupervisorConfig
from rsg.supervisor.alarms import AlarmHit, validate_alarm
from rsg.supervisor.sentinel import SentinelConfig
from rsg.supervisor.sentinel.hook import AidResult, compose_note
from rsg.supervisor.sentinel.sentinel import DangerSentinel, Decision
from rsg.supervisor.sentinel.signals import OWNED_ALARMS, Threat, structure_kind
from rsg.supervisor.sentinel.table import ATTACKING_SKILLS, FIRST_AID, AidContext, candidates
from rsg.supervisor.sentinel.testing import f3, free_fall, hb, hit, jump_down, hud, lava_hz, slot, under_feet_fluid, unknown_slot, view

ON = SentinelConfig(enabled=True)


# --- builders: rsg.supervisor.sentinel.testing ------------------------------------------------------------------------


def run(s, frames, running=None):
    """Feed (view, hits) frames; return the decisions."""
    out = []
    for fr in frames:
        v, hits = fr if isinstance(fr, tuple) else (fr, ())
        d, _rest = s.update(v, hits, running=running)
        if d is not None:
            out.append(d)
    return out


# --- config / flag ------------------------------------------------------------------------------------------------------


def test_flag_is_off_by_default_and_env_switches_it():
    assert SentinelConfig().enabled is False
    assert SentinelConfig.from_env({}).enabled is False
    assert SentinelConfig.from_env({"RSG_SENTINEL": "1"}).enabled is True
    c = SentinelConfig.from_env({"RSG_SENTINEL_JSON": '{"enabled": true, "max_freezes": 5}'})
    assert c.enabled and c.max_freezes == 5
    assert SentinelConfig.from_env({"RSG_SENTINEL_JSON": '{"enabled": true}', "RSG_SENTINEL": "0"}).enabled is False
    with pytest.raises(ValueError):
        SentinelConfig.from_env({"RSG_SENTINEL_JSON": "{oops"})


def test_supervisor_config_carries_the_flag_off(monkeypatch):
    monkeypatch.delenv("RSG_SENTINEL", raising=False)
    monkeypatch.delenv("RSG_SENTINEL_JSON", raising=False)
    assert SupervisorConfig().sentinel.enabled is False
    monkeypatch.setenv("RSG_SENTINEL", "true")
    assert SupervisorConfig().sentinel.enabled is True


# --- falls ------------------------------------------------------------------------------------------------------------


def test_fall_onset_fires_once_early_in_a_long_fall():
    s = DangerSentinel(ON)
    frames = [view(100 + t, f3=f3(y=y)) for t, y in free_fall(90.0, 30)[::3]]  # a capture every 3 ticks
    ds = run(s, frames)
    assert [d.threat for d in ds] == [Threat.FALL]
    drop = float(ds[0].detail.split()[1])
    assert 3.5 <= drop <= 6.0  # the first capture past the onset (captures every 3 ticks): a clutch from 20 blocks has ~12 ticks left
    assert ds[0].tick - 100 <= 12


@pytest.mark.parametrize(
    "name,ys",
    [
        ("jump in place", jump_down(64.0, 0.0)),
        ("1-block ledge hop", jump_down(66.0, 1.0)),
        ("2-block ledge hop", jump_down(66.0, 2.0)),
        ("staircase down", [64.0 - 0.25 * i for i in range(80)]),
    ],
)
def test_jumps_hops_and_stairs_are_not_falls(name, ys):
    s = DangerSentinel(ON)
    assert run(s, [view(200 + i, f3=f3(y=y)) for i, y in enumerate(ys)]) == [], name


def test_a_fall_first_seen_mid_air_fires_on_speed():
    s = DangerSentinel(ON)
    late = free_fall(90.0, 30)[9:]  # the first capture comes 3.3 blocks into the fall
    ds = run(s, [view(100 + t, f3=f3(y=y)) for t, y in late[::2]])
    assert [d.threat for d in ds] == [Threat.FALL] and ds[0].tick <= 113


def test_falls_in_water_or_a_teleport_are_not_falls():
    s = DangerSentinel(ON)
    frames = [view(100 + t, f3=f3(y=y), hud=hud(underwater=True)) for t, y in free_fall(90.0, 30)[::3]]
    assert run(s, frames) == []
    s = DangerSentinel(ON)
    assert run(s, [view(10, f3=f3(y=120.0)), view(12, f3=f3(y=64.0)), view(14, f3=f3(y=64.0))]) == []
    s = DangerSentinel(ON)  # a pearl 12 blocks down: faster than terminal velocity between two captures
    assert run(s, [view(10, f3=f3(y=80.0)), view(12, f3=f3(y=68.0)), view(14, f3=f3(y=68.0))]) == []


def test_the_watchdogs_fall_alarm_is_consumed_and_counts_as_a_fall():
    s = DangerSentinel(ON)
    d, rest = s.update(view(50), [hit("alarm.falling", 50, "falling 4.2 blocks")])
    assert d is not None and d.threat is Threat.FALL and rest == [] and d.consumed == ("alarm.falling",)


# --- lava -------------------------------------------------------------------------------------------------------------


def test_lava_under_the_feet_fires_after_two_frames():
    s = DangerSentinel(ON)
    ds = run(s, [view(10, f3=under_feet_fluid()), view(11, f3=under_feet_fluid())])
    assert [d.threat for d in ds] == [Threat.LAVA_BELOW]
    assert "under the feet" in ds[0].detail and "10,63,-4" in ds[0].detail


def test_lava_in_the_next_cell_is_ahead_not_below():
    s = DangerSentinel(ON)
    side = f3(x=10.5, y=64.0, z=-3.5, fluid=BlockPos(11, 63, -4), fluid_id="minecraft:lava")
    ds = run(s, [view(10, f3=side), view(11, f3=side)])
    assert [d.threat for d in ds] == [Threat.LAVA_AHEAD]


def test_lava_ahead_hysteresis_one_fire_per_episode():
    s = DangerSentinel(ON)
    near = [lava_hz(1.5, Vec3(2, 63, 0))]
    frames = [view(t, hazards=near) for t in range(10, 610, 4)]  # 30 s standing 1.5 blocks from lava
    ds = run(s, frames)
    assert [d.threat for d in ds] == [Threat.LAVA_AHEAD]
    # inside the hysteresis band (<= 3.5 blocks) the episode stays open; it never re-fires
    band = [view(t, hazards=[lava_hz(3.0, Vec3(2, 63, 0))]) for t in range(610, 900, 4)]
    assert run(s, band) == []
    assert s.episodes[(Threat.LAVA_AHEAD, "")].open


def test_lava_pops_and_far_lava_never_fire():
    s = DangerSentinel(ON)
    frames = []
    for i, t in enumerate(range(0, 2000, 4)):
        d = 1.5 if i % 7 == 0 else 2.5 + (i % 5)  # a one-frame blip every 7 frames, otherwise 2.5-6.5 blocks
        frames.append(view(t, hazards=[lava_hz(d, Vec3(3, 63, 0))]))
    assert run(s, frames) == []


def test_lava_ahead_same_spot_is_not_reported_twice_but_a_new_spot_is():
    s = DangerSentinel(ON)
    spot = Vec3(2, 63, 0)
    assert len(run(s, [view(10, hazards=[lava_hz(1.5, spot)]), view(12, hazards=[lava_hz(1.5, spot)])])) == 1
    # walk away (episode closes after clear_s, re-arms after cooldown_s), come back to the same pool at 30 s
    run(s, [view(t, hazards=[]) for t in range(14, 600, 10)])
    again = run(s, [view(600, hazards=[lava_hz(1.5, spot)]), view(602, hazards=[lava_hz(1.5, spot)])])
    assert again == [] and s.counts.get("suppressed.lava_ahead.same_spot", 0) >= 1
    other = Vec3(40, 63, 40)
    assert [d.threat for d in run(s, [view(700, hazards=[lava_hz(1.5, other)]), view(702, hazards=[lava_hz(1.5, other)])])] == [Threat.LAVA_AHEAD]


def test_lava_work_skills_get_no_lava_ahead_alarm_but_still_lava_below():
    s = DangerSentinel(ON)
    frames = [view(t, hazards=[lava_hz(1.0, Vec3(1, 63, 0))]) for t in range(10, 60, 2)]
    assert run(s, frames, running="portal.find_lava") == []
    ds = run(s, [view(100, f3=under_feet_fluid()), view(101, f3=under_feet_fluid())], running="portal.cast")
    assert [d.threat for d in ds] == [Threat.LAVA_BELOW]


def test_in_lava_overlay_fires_at_once_and_is_not_fire():
    s = DangerSentinel(ON)
    d, _ = s.update(view(10, hud=hud(on_fire=True, lava=True)), [hit("alarm.on_fire", 10)])
    assert d is not None and d.threat is Threat.LAVA_IN


def test_the_lava_alarm_hit_is_consumed_even_when_nothing_fires():
    s = DangerSentinel(ON)
    d, rest = s.update(view(10, hazards=[lava_hz(1.0)]), [hit("alarm.lava_in_view", 10)])
    assert d is None and rest == []  # first frame: unconfirmed, but the executive must not pause for it either


# --- fire, fireball, aggro, low health -----------------------------------------------------------------------------------


def test_fire_needs_two_frames():
    s = DangerSentinel(ON)
    assert run(s, [view(10, hud=hud(on_fire=True)), view(11, hud=hud(on_fire=False)), view(12, hud=hud(on_fire=True))]) == []
    assert [d.threat for d in run(s, [view(13, hud=hud(on_fire=True))])] == [Threat.FIRE]


def test_ghast_and_blaze_shots_and_fireball_detections_fire():
    s = DangerSentinel(ON)
    d, rest = s.update(view(10), [hit("alarm.ghast_shoots", 10, "subtitle ghast shoots (left)"), hit("alarm.hostile.zombie_groans", 10)])
    assert d is not None and d.threat is Threat.FIREBALL and d.signal.alarm_id == "alarm.ghast_shoots"
    assert "hostile.zombie_groans" in ",".join(d.also)  # named in the note, answered by this response
    s = DangerSentinel(ON)
    fb = Detection(cls="entity.minecraft.fireball", distance_est=9.0, confidence=0.9)
    d, _ = s.update(view(10, detections=[fb]), [])
    assert d is not None and d.threat is Threat.FIREBALL and "fireball 9" in d.detail
    s = DangerSentinel(ON)
    far = Detection(cls="entity.minecraft.fireball", distance_est=40.0, confidence=0.9)
    assert s.update(view(10, detections=[far]), [])[0] is None


@pytest.mark.parametrize("aid", sorted(a for a in OWNED_ALARMS if "piglin" in a or "hoglin" in a or "zoglin" in a))
def test_piglin_and_hoglin_aggro_fire(aid):
    s = DangerSentinel(ON)
    d, rest = s.update(view(10), [hit(aid, 10)])
    assert d is not None and d.threat is Threat.AGGRO and rest == []


def test_other_alarms_pass_through_untouched():
    s = DangerSentinel(ON)
    hs = [hit("alarm.creeper_hiss", 10), hit("alarm.hostile.zombie_groans", 10), hit("alarm.low_air", 10)]
    d, rest = s.update(view(10), hs)
    assert d is None and [h.alarm_id for h in rest] == [h.alarm_id for h in hs]


def test_low_health_hysteresis():
    s = DangerSentinel(ON)  # retreat_health_hp 10 -> fire below 10, clear at >= 14
    assert run(s, [view(10, hud=hud(9.0))]) == []
    assert [d.threat for d in run(s, [view(11, hud=hud(9.0))])] == [Threat.LOW_HEALTH]
    assert run(s, [view(t, hud=hud(12.0)) for t in range(12, 400, 5)]) == []  # in the band: open, no repeat
    assert s.episodes[(Threat.LOW_HEALTH, "")].open
    run(s, [view(t, hud=hud(16.0)) for t in range(400, 700, 5)])
    assert not s.episodes[(Threat.LOW_HEALTH, "")].open
    assert [d.threat for d in run(s, [view(800, hud=hud(8.0)), view(801, hud=hud(8.0))])] == [Threat.LOW_HEALTH]


def test_low_health_threshold_follows_the_risk_policy():
    pol = RiskPolicy(retreat_health_hp=14.0)
    s = DangerSentinel(ON, risk=lambda: pol)
    assert [d.threat for d in run(s, [view(10, hud=hud(13.0)), view(11, hud=hud(13.0))])] == [Threat.LOW_HEALTH]


# --- severity, chains, re-fires, false alarms, rate limit ---------------------------------------------------------


def test_the_most_severe_threat_wins_and_the_other_fires_next():
    s = DangerSentinel(ON)
    v1 = view(10, f3=under_feet_fluid(), hud=hud(on_fire=True))
    v2 = view(11, f3=under_feet_fluid(), hud=hud(on_fire=True))
    ds = run(s, [v1, v2])
    assert [d.threat for d in ds] == [Threat.LAVA_BELOW] and "fire" in ds[0].also
    d, _ = s.update(view(12, hud=hud(on_fire=True)), [])
    assert d is not None and d.threat is Threat.FIRE  # re-armed: the chained first aid


def test_escalation_only_for_a_more_severe_danger():
    s = DangerSentinel(ON)
    d, _ = s.update(view(10, hud=hud(on_fire=True)), [], escalate_over=Threat.LAVA_BELOW)
    assert d is None
    s.update(view(11, hud=hud(on_fire=True)), [], escalate_over=Threat.LAVA_BELOW)
    frames = [view(20 + t, f3=f3(y=y)) for t, y in free_fall(90.0, 30)[::3]]
    got = [s.update(v, [], escalate_over=Threat.LAVA_BELOW)[0] for v in frames]
    assert [d.threat for d in got if d is not None] == [Threat.FALL]


def test_a_failed_first_aid_refires_once_then_never():
    s = DangerSentinel(ON)
    lava = [lava_hz(1.0, Vec3(1, 63, 0))]
    ds = run(s, [view(10, hazards=lava), view(11, hazards=lava)])
    s.first_aid_result(ds[0], False)
    later = run(s, [view(t, hazards=lava) for t in range(12, 1200, 10)])
    assert len(later) == 1 and later[0].refire == 1
    s.first_aid_result(later[0], False)
    assert run(s, [view(t, hazards=lava) for t in range(1200, 2400, 10)]) == []


def test_a_false_alarm_closes_the_episode_and_keeps_quiet():
    s = DangerSentinel(ON)
    fire = hud(on_fire=True)
    ds = run(s, [view(10, hud=fire), view(11, hud=fire)])
    s.first_aid_result(ds[0], None, false_alarm=True, tick=11)
    assert run(s, [view(t, hud=fire) for t in range(12, 600, 4)]) == []  # 30 s quiet
    assert [d.threat for d in run(s, [view(t, hud=fire) for t in range(620, 640, 4)])] == [Threat.FIRE]


def test_freeze_rate_limit_keeps_first_aid_but_withholds_notes():
    s = DangerSentinel(ON)  # 3 freezes per 30 s IGT
    events = [
        (10, dict(hud=hud(on_fire=True))),
        (60, dict(hud=hud(9.0))),
        (100, dict(f3=under_feet_fluid())),
        (140, dict(hazards=[lava_hz(1.0, Vec3(30, 63, 30))])),
    ]
    decisions = []
    for t, kw in events:
        for k in range(2):
            d, _ = s.update(view(t + k, **kw), [])
            if d is not None:
                decisions.append(d)
                if d.freeze:
                    s.note_freeze(d.tick)
    assert [d.freeze for d in decisions] == [True, True, True, False]
    assert s.counts.get("rate_limited.lava_ahead") == 1


# --- need for thought ---------------------------------------------------------------------------------------------------


def test_unknown_screen_during_a_skill_is_a_thought_trigger():
    s = DangerSentinel(ON)
    scr = ScreenState(screen=ScreenType.UNKNOWN)
    ds = run(s, [view(10, screen=scr), view(11, screen=scr)], running="overworld.walk_to")
    assert [d.threat for d in ds] == [Threat.UNKNOWN_SCREEN] and not ds[0].is_danger
    s = DangerSentinel(ON)
    assert run(s, [view(10, screen=scr), view(11, screen=scr)], running=None) == []


def test_entering_a_fortress_once_per_structure():
    s = DangerSentinel(ON)
    nb = f3(dim=Dimension.NETHER, block=BlockPos(5, 70, 5), block_id="minecraft:nether_bricks")
    ds = run(s, [view(10, f3=nb), view(11, f3=nb)], running="nether.travel")
    assert [(d.threat, d.key) for d in ds] == [(Threat.STRUCTURE, "fortress")]
    assert run(s, [view(t, f3=nb) for t in range(20, 3000, 40)], running="nether.travel") == []
    s = DangerSentinel(ON)
    assert run(s, [view(10, f3=nb), view(11, f3=nb)], running="nether.fortress_approach") == []


def test_a_structure_the_phase_is_already_about_is_not_news():
    s = DangerSentinel(ON)
    sb = f3(y=30.0, block=BlockPos(5, 30, 5), block_id="minecraft:stone_bricks")
    assert run(s, [view(10, f3=sb, phase="stronghold"), view(11, f3=sb, phase="stronghold")], running="overworld.walk_to") == []
    s = DangerSentinel(ON)
    assert [d.key for d in run(s, [view(10, f3=sb, phase="exit_locate"), view(11, f3=sb, phase="exit_locate")], running="endgame.triangulate_dig")] == []  # endgame.* skill
    assert [d.key for d in run(s, [view(20, f3=sb, phase="exit_locate"), view(21, f3=sb, phase="exit_locate")], running="overworld.walk_to")] == ["stronghold"]


def test_structure_blocks_are_dimension_and_depth_checked():
    assert structure_kind("minecraft:nether_bricks", Dimension.OVERWORLD, 30.0) is None
    assert structure_kind("minecraft:stone_bricks", Dimension.OVERWORLD, 70.0) is None  # ruined portal / igloo height
    assert structure_kind("minecraft:stone_bricks", Dimension.OVERWORLD, 30.0) == "stronghold"
    assert structure_kind("minecraft:end_portal_frame", Dimension.OVERWORLD, 80.0) == "stronghold"
    assert structure_kind("minecraft:gilded_blackstone", Dimension.NETHER, 40.0) == "bastion"
    assert structure_kind("minecraft:blackstone", Dimension.NETHER, 40.0) is None  # basalt deltas


def test_a_key_item_vanishing_mid_skill_is_a_thought_trigger():
    s = DangerSentinel(ON)
    have = hb("minecraft:iron_pickaxe", "minecraft:water_bucket")
    gone = hb("minecraft:water_bucket")
    ds = run(s, [view(10, hud=have), view(11, hud=gone), view(12, hud=gone), view(13, hud=gone)], running="overworld.mine_iron")
    assert [(d.threat, d.key) for d in ds] == [(Threat.INVENTORY_CHANGE, "pickaxe")]
    assert run(s, [view(t, hud=gone) for t in range(14, 40)], running="overworld.mine_iron") == []


def test_no_inventory_trigger_between_calls_or_after_a_death():
    from rsg.core.observation import DeathInfo

    s = DangerSentinel(ON)
    have, gone = hb("minecraft:iron_pickaxe"), hb()
    assert run(s, [view(10, hud=have)] + [view(t, hud=gone) for t in range(11, 20)], running=None) == []
    s = DangerSentinel(ON)
    run(s, [view(10, hud=have)], running="overworld.walk_to")
    run(s, [view(11, hud=gone, death=DeathInfo(dead=True))], running="overworld.walk_to")
    assert run(s, [view(t, hud=gone) for t in range(12, 20)], running="overworld.walk_to") == []


def test_expected_uses_and_unread_slots_are_not_inventory_changes():
    s = DangerSentinel(ON)
    have = hb("minecraft:water_bucket")
    used = hb("minecraft:cobblestone")
    assert run(s, [view(10, hud=have)] + [view(t, hud=used) for t in range(11, 20)], running="portal.cast") == []
    s = DangerSentinel(ON)
    unread = hud(hotbar=[unknown_slot()] + [slot() for _ in range(8)])
    assert run(s, [view(10, hud=hb("minecraft:iron_pickaxe"))] + [view(t, hud=unread) for t in range(11, 20)], running="overworld.walk_to") == []
    s = DangerSentinel(ON)
    assert run(s, [view(10, hud=hb("minecraft:iron_pickaxe"))] + [view(t, hud=hb()) for t in range(11, 20)], running="overworld.craft_kit") == []


# --- the reflex table ------------------------------------------------------------------------------------------------------


def ctx(v, *, pause=True, signal=None):
    return AidContext(view=v, tier_pause=pause, lava_safe_blocks=4.0, signal=signal)


ALL = lambda name: True  # noqa: E731


def test_every_danger_has_a_row_and_no_row_attacks():
    for t in (Threat.FALL, Threat.LAVA_IN, Threat.LAVA_BELOW, Threat.LAVA_AHEAD, Threat.FIRE, Threat.FIREBALL, Threat.AGGRO, Threat.LOW_HEALTH):
        assert t in FIRST_AID and FIRST_AID[t].aids
    for row in FIRST_AID.values():
        assert not {a.skill for a in row.aids} & ATTACKING_SKILLS


def test_table_names_only_registered_runner_skills():
    from rsg.runner.registry import build_skill_registry

    reg = build_skill_registry()
    for row in FIRST_AID.values():
        for a in row.aids:
            assert a.skill in reg, a.skill


def test_aggro_threat_response_never_fights():
    h = hit("alarm.hostile.piglin_angry", 10)
    s = DangerSentinel(ON)
    d, _ = s.update(view(10), [h])
    cands, _ = candidates(Threat.AGGRO, ctx(view(10), signal=d.signal), ALL)
    skill, params = cands[0]
    assert skill == "survival.threat_response" and params["forbid_fight"] is True and params["mode"] == "pause"
    assert params["cues"][0]["mob_class"] == "piglin"
    from rsg.skills.survival.threat_response import ThreatParams

    ThreatParams(**params)  # the cue shape the skill accepts


def test_no_blind_retreat_next_to_lava():
    near = view(10, hud=hud(8.0), hazards=[lava_hz(2.0)])
    cands, skipped = candidates(Threat.LOW_HEALTH, ctx(near), ALL)
    assert [c[0] for c in cands] == ["survival.seal_and_eat"]
    assert any("retreat_and_eat" in s and "lava" in s for s in skipped)
    far = view(10, hud=hud(8.0), hazards=[lava_hz(9.0)])
    assert [c[0] for c in candidates(Threat.LOW_HEALTH, ctx(far), ALL)[0]] == ["survival.seal_and_eat", "reflex.retreat_and_eat"]


def test_water_clutch_only_where_water_works():
    nether = view(10, f3=f3(dim=Dimension.NETHER))
    assert candidates(Threat.FALL, ctx(nether), ALL)[0] == []
    no_bucket = view(10, hud=hb("minecraft:cobblestone"))
    assert candidates(Threat.FALL, ctx(no_bucket), ALL)[0] == []
    bucket = view(10, hud=hb("minecraft:water_bucket"))
    assert [c[0] for c in candidates(Threat.FALL, ctx(bucket), ALL)[0]] == ["reflex.water_bucket_save"]
    unread = view(10, hud=hud())
    assert [c[0] for c in candidates(Threat.FALL, ctx(unread), ALL)[0]] == ["reflex.water_bucket_save"]


def test_unregistered_aids_are_skipped():
    cands, skipped = candidates(Threat.FIRE, ctx(view(10)), lambda n: False)
    assert cands == [] and skipped == ["reflex.extinguish: not registered"]


# --- the note -------------------------------------------------------------------------------------------------------------


def test_note_is_one_short_line():
    d = Decision(threat=Threat.LAVA_BELOW, detail="lava under the feet at 10,63,-4 (F3 fluid) " + "x" * 80, tick=10, view_seq=1, also=("fire", "alarm.hostile.zombie_groans"))
    r = AidResult(d, runs=[{"threat": "lava_below", "skill": "reflex.lava_ledge_guard", "status": "succeeded", "reason": "core.ok"}], ok=True)
    f = Decision(threat=Threat.FIRE, detail="on fire", tick=12, view_seq=2)
    r2 = AidResult(f, runs=[{"threat": "fire", "skill": "reflex.extinguish", "status": "failed", "reason": "reflex.still_on_fire"}], ok=False)
    line = compose_note([r, r2], froze=True, withheld=2, max_chars=118)
    assert len(line) <= 118 and "\n" not in line
    assert line.startswith("DANGER lava_below: lava under the feet")
    assert "aid lava_ledge_guard ok" in line and "then fire aid extinguish still_on_fire" in line  # the detail is cut first, extras dropped
    short = compose_note([AidResult(f, runs=r2.runs, ok=False)], froze=True, withheld=1, max_chars=118)
    assert short == "DANGER fire: on fire; aid extinguish still_on_fire; frozen; +1 withheld"
    t = Decision(threat=Threat.STRUCTURE, detail="entered a fortress? minecraft:nether_bricks at 5,70,5", tick=1, view_seq=1, key="fortress")
    assert compose_note([AidResult(t)], froze=True, withheld=0, max_chars=118).startswith("THINK structure: entered a fortress?")
    nofa = AidResult(Decision(threat=Threat.FALL, detail="falling 4.1 blocks", tick=1, view_seq=1), skipped=["reflex.water_bucket_save: no water bucket in the hotbar, or the Nether"])
    assert "keys released, no aid (no water bucket" in compose_note([nofa], froze=True, withheld=0, max_chars=118)


# --- budget ---------------------------------------------------------------------------------------------------------------


def test_update_cost_is_inside_the_5ms_budget():
    s = DangerSentinel(ON)
    dets = [Detection(cls=f"entity.minecraft.zombie", distance_est=5.0 + i, confidence=0.9) for i in range(20)]
    hzs = [lava_hz(6.0 + i, Vec3(10 + i, 63, 0)) for i in range(20)]
    items = ["minecraft:iron_pickaxe", "minecraft:water_bucket", "minecraft:ender_pearl", "minecraft:cobblestone", "minecraft:bread", "minecraft:flint_and_steel", "minecraft:white_bed", "minecraft:iron_axe", "minecraft:oak_planks"]
    hs = [hit("alarm.hostile.zombie_groans", 0), hit("alarm.creeper_hiss", 0)]
    t0 = time.perf_counter()
    for i in range(2000):
        v = view(i * 2, seq=i + 1, detections=dets, hazards=hzs, hud=hb(*items), f3=f3(y=64.0 + math.sin(i) * 0.1))
        s.update(v, hs, running="overworld.walk_to")
    wall = (time.perf_counter() - t0) / 2000 * 1000
    st = s.stats.as_dict()
    assert st["updates"] == 2000
    assert st["p99_ms"] < 5.0, st
    assert wall < 50.0  # building the test views dominates; the sentinel's own cost is the stats above
