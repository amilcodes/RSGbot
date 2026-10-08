"""Live S1 2026-10-07 (attempt 162022, a snowy peak at y 110): the coded safety layers, not the
planner, kept the player on the mountain.

* Harmless falls: 3.3- and 4.0-block steps down (0.5-1 heart at full health; 1.16 fall damage is
  ceil(distance - 3)) froze the game and escalated to the top-level model as DANGER falls. A fall that
  costs at most 2 HP and leaves at least 10 is now watched only (sentinel HOLD, no ``alarm.falling``);
  deep falls and any damaging fall at low health still fire.
* Lava false alarm: "lava 0.6 blocks away (margin 2)" with F3 "Client Light: 15 (15 sky, 0 block)"
  (a rose bush beside the player, see tests/perception_detector/test_flower_not_lava.py). Lava emits
  light 15; a pixel sighting that close with block light <= 4 is refuted. The F3 targeted-fluid line
  and non-pixel readings are never refuted.
"""

from __future__ import annotations

import pytest

from rsg.core.observation import F3Readout, HazardKind, HazardObservation
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.supervisor.alarms import AlarmWatchdog
from rsg.supervisor.sentinel import SentinelConfig
from rsg.supervisor.sentinel.sentinel import DangerSentinel
from rsg.motor.physics import fall_damage_hp, fall_is_harmless
from rsg.supervisor.sentinel.signals import Threat
from rsg.supervisor.sentinel.testing import free_fall, hud, view
from rsg.supervisor.testing import reading

ON = SentinelConfig(enabled=True)


def walk_off(y0: float, drop: float) -> list[float]:
    """Walking off a ledge ``drop`` blocks high (free fall from rest), then standing on the landing."""
    ys = [y0, y0]
    for _, y in free_fall(y0, 60)[1:]:
        if y <= y0 - drop:
            break
        ys.append(y)
    return ys + [y0 - drop] * 6


def f3(y: float, *, light: int | None = 15, fluid: BlockPos | None = None, fluid_id: str | None = None) -> F3Readout:
    return F3Readout(xyz=Vec3(0.5, y, 0.5), facing=Facing(0.0, 30.0), dimension=Dimension.OVERWORLD, light_block=light, targeted_fluid=fluid, targeted_fluid_id=fluid_id)


def run(s: DangerSentinel, frames: list) -> list:
    out = []
    for v in frames:
        d, _ = s.update(v, ())
        if d is not None:
            out.append(d)
    return out


def fall_frames(ys: list[float], health: float) -> list:
    return [view(100 + i, f3=f3(y), hud=hud(health=health)) for i, y in enumerate(ys)]


# --- the damage model ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("drop,hp", [(2.0, 0), (3.0, 0), (3.3, 1), (4.0, 1), (5.0, 2), (5.2, 3), (8.0, 5)])
def test_fall_damage_is_the_distance_beyond_three_blocks_rounded_up(drop, hp):
    assert fall_damage_hp(drop) == hp


def test_harmless_means_at_most_two_hp_and_ten_left():
    assert fall_is_harmless(4.0, 20.0) and fall_is_harmless(5.0, 16.0)
    assert not fall_is_harmless(6.0, 20.0)  # 3 HP
    assert not fall_is_harmless(4.0, 10.0)  # would leave 9
    assert fall_is_harmless(3.0, None) and not fall_is_harmless(4.0, None)  # health unknown: only a free fall


# --- the sentinel ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("drop", [3.3, 4.0, 5.0])
def test_a_harmless_step_down_never_freezes_or_escalates(drop):
    s = DangerSentinel(ON)
    assert run(s, fall_frames(walk_off(110.0, drop), 20.0)) == []
    assert s.fall.harmless >= 0


def test_the_same_step_at_low_health_is_still_a_fall():
    s = DangerSentinel(ON)
    ds = run(s, fall_frames(walk_off(110.0, 4.5), 11.0))  # 2 HP would leave 9 (< 10); 11 is not yet low health
    assert [d.threat for d in ds] == [Threat.FALL]


def test_a_deep_fall_still_fires_at_full_health():
    s = DangerSentinel(ON)
    ds = run(s, fall_frames(walk_off(110.0, 9.0), 20.0))
    assert [d.threat for d in ds] == [Threat.FALL]


# --- the watchdog's alarm.falling (the pause without the sentinel) ---------------------------------------------------


def _alarms() -> AlarmWatchdog:
    from rsg.core.events import EventBus

    return AlarmWatchdog(TimingTier.PAUSE, EventBus(run_id="t"))


def falling_hits(ys: list[float], health: float) -> list[str]:
    w = _alarms()
    out = []
    for i, y in enumerate(ys):
        for h in w.check(view(100 + i, f3=f3(y), hud=hud(health=health))):
            if h.alarm_id == "alarm.falling":
                out.append(h.detail)
    return out


def test_the_falling_alarm_ignores_a_four_block_step_at_full_health_but_not_a_deep_fall():
    assert falling_hits(walk_off(110.0, 4.0), 20.0) == []
    assert falling_hits(walk_off(110.0, 4.5), 11.0) != []
    assert falling_hits(walk_off(110.0, 9.0), 20.0) != []


# --- lava: the F3 block light ----------------------------------------------------------------------------------------


def lava_view(tick: int, *, light: int | None, prov: Provenance = Provenance.PIXEL_DETECTOR, f3_kw: dict | None = None):
    near = [HazardObservation(kind=HazardKind.LAVA, distance_est=0.6, position=Vec3(1.5, 64.0, 0.5), confidence=0.9)]
    return view(tick, f3=f3(64.0, light=light, **(f3_kw or {})), hazards=reading(near, prov))


def lava_decisions(light: int | None, *, prov: Provenance = Provenance.PIXEL_DETECTOR, f3_kw: dict | None = None) -> list:
    s = DangerSentinel(ON)
    return [d.threat for d in run(s, [lava_view(t, light=light, prov=prov, f3_kw=f3_kw) for t in range(10, 40, 2)])]


def test_a_pixel_lava_sighting_in_the_dark_of_block_light_zero_is_refuted():
    assert lava_decisions(0) == []
    assert lava_decisions(3) == []


def test_real_lava_light_keeps_the_alarm():
    assert lava_decisions(13) == [Threat.LAVA_AHEAD]
    assert lava_decisions(None) == [Threat.LAVA_AHEAD]  # light unread: nothing refuted


def test_the_crosshair_on_lava_and_non_pixel_readings_are_never_refuted():
    side = {"fluid": BlockPos(1, 63, 0), "fluid_id": "minecraft:lava"}
    assert lava_decisions(0, f3_kw=side) == [Threat.LAVA_AHEAD]
    assert lava_decisions(0, prov=Provenance.SIM) == [Threat.LAVA_AHEAD]


def test_the_lava_alarm_follows_the_same_rule():
    w = _alarms()
    hits = [h.alarm_id for t in range(10, 20, 2) for h in w.check(lava_view(t, light=0))]
    assert "alarm.lava_in_view" not in hits
    w = _alarms()
    hits = [h.alarm_id for t in range(10, 20, 2) for h in w.check(lava_view(t, light=14))]
    assert "alarm.lava_in_view" in hits
