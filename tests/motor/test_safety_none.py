"""The user 2026-10-10: "remove all safeties". ``MotorConfig.safety: none`` (the advisory-pure arm): the hard stops are
warnings in the result like the soft refusals, nothing stops a primitive, the model decides. ``standard`` and ``minimal``
keep the hard stops."""

from __future__ import annotations

import pytest

from rsg.bodies.sim.testkit import fill, flat_world
from rsg.commander.config import CommanderConfig, motor_safety
from rsg.motor.context import MotorConfig


@pytest.mark.parametrize("safety", ["standard", "minimal"])
async def test_the_hard_stops_hold_below_none(rig, safety):
    w = flat_world(seed=2)
    fill(w, -3, 69, 4, 3, 69, 5, "minecraft:lava")
    r = await rig(w, config=MotorConfig(safety=safety))
    res = await r.m.move.walk_to((0.5, 9.5), 0.3)
    assert not res.ok and res.reason == "motor.lava_ahead"


async def test_safety_none_walks_on_with_a_warning(rig):
    w = flat_world(seed=2)
    fill(w, -3, 69, 4, 3, 69, 5, "minecraft:lava")
    r = await rig(w, config=MotorConfig(safety="none"))
    res = await r.m.move.walk_to((0.5, 9.5), 0.3)
    assert res.reason != "motor.lava_ahead", res
    assert r.player.z > 4.0  # it went into the lava: the model's call
    assert res.reason == "motor.took_damage"  # damage hands control back to the model (not a refusal)


def test_the_pure_arm_can_ask_for_none():
    pure = {"control": "advisory", "advisory": {"interlocks": False}}
    assert motor_safety(CommanderConfig(**pure)) == "minimal"
    assert motor_safety(CommanderConfig(**{**pure, "advisory": {"interlocks": False, "motor_safety": "none"}})) == "none"
    assert motor_safety(CommanderConfig(advisory={"motor_safety": "none"})) == "standard"  # only the advisory-pure arm
