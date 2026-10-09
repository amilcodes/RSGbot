"""The short leash: while lava, fire, drowning or fresh damage was reported recently, every skill hands back within
danger_slice_s of game time (live S2_portal 2026-10-09: prepare_pool ran blind for seconds while lava poured in)."""

from rsg.commander.advisory import Advisory, AdvisoryBus, danger_near
from rsg.commander.config import AdvisoryConfig


def _bus(now):
    return AdvisoryBus(AdvisoryConfig(), now=lambda: now[0])


def test_lava_or_damage_puts_the_controller_on_the_short_leash():
    now = [100.0]
    bus = _bus(now)
    assert not danger_near(bus, 10.0)
    bus.post(Advisory("alarm", "alarm.lava_in_view", "warn", "lava at 1.4 blocks (margin 2)", igt_s=100.0, last_s=100.0))
    assert danger_near(bus, 10.0)
    now[0] = 115.0  # 15 s later, not refreshed: off the leash
    assert not danger_near(bus, 10.0)
    bus.post(Advisory("alarm", "alarm.health_drop", "high", "health 20 -> 16 within 1 s", igt_s=115.0, last_s=115.0))
    assert danger_near(bus, 10.0)


def test_unrelated_advisories_keep_the_long_slices():
    now = [50.0]
    bus = _bus(now)
    bus.post(Advisory("supervisor.stall", "stall", "warn", "no ledger progress for 120 s", igt_s=50.0, last_s=50.0))
    bus.post(Advisory("alarm", "alarm.lava_in_view", "info", "lava far away", igt_s=50.0, last_s=50.0))
    assert not danger_near(bus, 10.0)


def test_the_pure_arm_has_a_one_second_danger_slice():
    from rsg.commander.config import CommanderConfig
    from rsg.live.parallel import split_arm

    _, ov = split_arm("direct2@pure")
    c = CommanderConfig.model_validate(ov)
    assert c.advisory.danger_slice_s == 1.0 and c.advisory.slice_s == 60.0
