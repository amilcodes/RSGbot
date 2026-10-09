"""2026-10-09 [portal-pure]: under minimal safety a skill's outcome detail leads with the skill's own words and its
numbers; the safety warnings follow, repeats counted. Live-like portal sim: three identical "sneak:lava_seen not
forced" warnings filled the 200 characters the model sees and hid why build_portal failed."""

from __future__ import annotations

from rsg.bodies.sim.testkit import flat_world
from rsg.motor import MotorConfig
from rsg.skills.overworld.base import FieldRun
from rsg.skills.survival.base import SkillFailure

SNEAK = "gate.edge.sneak_near_edge"


async def test_repeated_warnings_are_counted_not_repeated(rig):
    r = await rig(flat_world(seed=61), config=MotorConfig(safety="minimal"))
    for _ in range(3):
        r.mc.soft_refusal(SNEAK, "sneak:lava_seen not forced; walking upright")
    r.mc.soft_refusal("motor.refused_underfoot", "the block under the feet")
    text = r.mc.warnings_text()
    assert text.startswith("safety warnings (4): ")
    assert text.count("sneak:lava_seen") == 1 and "(x3)" in text and "refused_underfoot" in text


async def test_a_skill_failure_detail_comes_before_the_warnings(rig):
    r = await rig(flat_world(seed=62), motor_config=MotorConfig(safety="minimal"))
    run = FieldRun(r.ctx)
    for _ in range(3):
        run.mc.soft_refusal(SNEAK, "sneak:lava_seen not forced; walking upright")
    out = run.failed(SkillFailure("portal.pool_too_small", "9 lava cells known, 10 needed"))
    assert out.detail.startswith("9 lava cells known, 10 needed"), out.detail
    assert "safety warnings (3)" in out.detail
