"""2026-10-09 [portal-pure], live S2_portal 062544 / 060940 (main ee9cbb1).

* 062544: the first cast scooped lava twice, but each scoop read "no lava": the frame read right after the click still
  showed the empty bucket. Both buckets ended full of lava, the contact water could not be scooped back, and the water
  left in the contact cell later met lava there: every resumed build_portal then failed ``portal.pour_failed`` because
  the contact cell's own block hid the faces it pours against. A use is now read again while the hotbar lags, a scoop
  is judged by the filled bucket, a block found in a contact cell is dug out before the water is staged, and obsidian
  there (no iron pickaxe digs it) gives the recorded frame up for a new site.
* 060940: a trench dig exposed lava and the skill stopped (``motor.lava_exposed``, a hard stop). Only the recorded
  pool's own lava beside a dug cell is expected; any other lava still stops it.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos
from rsg.motor.context import MotorConfig
from rsg.skills.portal import CAST, FIND_LAVA, LIGHT, PREPARE_POOL

pytestmark = pytest.mark.slow


def lag_hud_after_use(body: Any) -> None:
    """The first capture after each use shows the hotbar from before the click (a lagging frame)."""
    from rsg.core.observation import ObsChannel

    state: dict[str, Any] = {"last_hud": None, "stale": False}
    original_capture, original_use = body.capture, body.use

    async def use(*a: Any, **k: Any) -> Any:
        state["stale"] = True
        return await original_use(*a, **k)

    async def capture(*a: Any, **k: Any) -> Any:
        obs = await original_capture(*a, **k)
        if state["stale"] and state["last_hud"] is not None:
            state["stale"] = False
            return obs.model_copy(update={"readings": {**obs.readings, ObsChannel.HUD: state["last_hud"]}})
        state["last_hud"] = obs.get(ObsChannel.HUD)
        return obs

    body.use, body.capture = use, capture


async def test_the_cast_survives_a_hotbar_that_lags_one_frame(make_harness, run_skill):
    h = await make_harness("lava_pool_portal_site", 1, buckets=2)
    lag_hud_after_use(h.body)
    mc = MotorConfig(safety="minimal")
    for sk in (FIND_LAVA, PREPARE_POOL, CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.success()


async def test_obsidian_left_in_the_contact_cell_moves_the_frame_on_resume(make_harness, run_skill):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_portal_failures import recorded_plan

    h = await make_harness("lava_pool_portal_site", 2)
    mc = MotorConfig(safety="minimal")
    for sk in (FIND_LAVA, PREPARE_POOL):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    plan = recorded_plan(h)
    contact = plan.at(*plan.cast_steps()[0].contact)
    w = h.world
    w.store(w.player.dim).set(contact.x, contact.y, contact.z, w.blocks.id("minecraft:obsidian"), 0)  # an earlier pour's leftover
    from rsg.bodies.sim.testkit import give

    w.player.inventory.remove("minecraft:bucket", 1)
    give(w, ("minecraft:water_bucket", 1))  # the staged water turned into that obsidian: the model refilled at the pond
    out = await run_skill(h, PREPARE_POOL, motor_config=mc)  # the resume would stage water in that cell
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert "is spoiled" in out.detail and "planning a new site" in out.detail  # obsidian: no iron pickaxe digs it
    for sk in (CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)


def test_only_the_pools_own_lava_is_an_expected_exposure():
    from rsg.skills.portal.skills import pool_lava_only

    pool = {BlockPos(x, 68, z) for x in range(-80, -75) for z in range(-16, -12)}
    beside = BlockPos(-75, 68, -14)  # dug next to the pool's east row
    assert pool_lava_only(pool, [(-74.5, 68.9, -15.5)], beside) is False  # lava outside the pool: still a stop
    assert pool_lava_only(pool, [(-76.5, 68.9, -13.5)], beside) is True
    assert pool_lava_only(pool, [], beside) is True  # no position reported: the pool lies beside the cell
    assert pool_lava_only(pool, [], BlockPos(-70, 68, -13)) is False  # live 060940: 6 blocks from the pool
