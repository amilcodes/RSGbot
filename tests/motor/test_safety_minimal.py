"""MotorConfig.safety: "standard" (every refusal stops) vs "minimal" (the advisory-pure arm: soft refusals go ahead as
warnings carried in the outcome detail and a ``motor.safety_warning`` event; the hard stops still stop).

Live blocker 2026-10-09 (FULL_to_nether 20261009-005111, direct2 advisory-pure): mine_down / staircase / tunnel
stopped after every broken block with ``motor.hazards_unreadable`` ("broke ... but the hazard channel is unknown").
The pixel hazard reading verifies 2-5 % of the frame (the F3 exclusion rects cover the left half and most of the right
half), so the opened cell is almost never in the verified view.
"""

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.commander.config import CommanderConfig, motor_safety
from rsg.motor import MotorConfig
from rsg.motor.context import HARD_STOPS
from rsg.motor.events import MotorSafetyWarning

PICK = "minecraft:stone_pickaxe"
MINIMAL = MotorConfig(safety="minimal")


def test_the_switch_is_derived_from_the_commander_config():
    assert MotorConfig().safety == "standard"
    assert motor_safety(CommanderConfig()) == "standard"
    assert motor_safety(CommanderConfig(control="advisory")) == "standard"  # advisory with its interlocks
    assert motor_safety(CommanderConfig(control="advisory", advisory={"interlocks": False})) == "minimal"  # advisory-pure
    assert motor_safety(CommanderConfig(advisory={"interlocks": False})) == "standard"  # guarded is never minimal


async def test_minimal_unknown_hazards_after_a_break_are_a_warning_and_the_staircase_goes_on(rig):
    # the twin of tests/motor/test_safety_rules.py::test_unknown_hazards_after_a_break_stop_a_staircase (standard)
    w = flat_world(seed=2, perception_dropout={"hazards": 1.0})
    give(w, (PICK, 1))
    fill(w, -6, 60, -6, 6, 69, 6, "minecraft:stone")
    r = await rig(w, config=MINIMAL)
    res = await r.m.move.staircase_down(64, "south", tool=PICK)
    assert res.ok, res
    assert r.player.y < 66.0
    warns = r.mc.safety_warnings
    assert warns and all(x.startswith("motor.hazards_unreadable") for x in warns)
    assert "safety warnings" in r.mc.warnings_text()
    ev = [e for e in r.h.sink.events if isinstance(e, MotorSafetyWarning)]
    assert ev and ev[0].reason == "motor.hazards_unreadable"


async def test_standard_still_stops_on_unknown_hazards_after_a_break(rig):
    w = flat_world(seed=2, perception_dropout={"hazards": 1.0})
    give(w, (PICK, 1))
    fill(w, -6, 60, -6, 6, 69, 6, "minecraft:stone")
    r = await rig(w)
    res = await r.m.move.staircase_down(64, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.hazards_unreadable", res
    assert r.mc.safety_warnings == []


async def test_minimal_still_stops_on_lava_a_break_exposes(rig):
    w = flat_world(seed=8)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    set_block(w, 0, 66, 4, "minecraft:lava")
    give(w, (PICK, 1))
    r = await rig(w, config=MINIMAL)
    res = await r.m.move.staircase_down(55, "south", tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_exposed", "motor.lava_ahead")
    assert r.player.health == 20 and r.player.fire_ticks == 0


def test_hard_stops_are_never_soft():
    for reason in ("motor.lava_ahead", "motor.void_ahead", "motor.lava_exposed", "motor.refused_pumpkin", "motor.refused_bed_dimension", "motor.refused_pearl_in_end", "motor.refused_lava_bucket"):
        assert reason in HARD_STOPS
