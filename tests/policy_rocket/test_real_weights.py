"""Real ROCKET-3 + SAM 2.1-tiny through policy_rocket.interact (skipped without torch, timm,
sam2 or the checkpoints under models/).

Not a capability test: the frame is synthetic (no screen capture) and the world is the
simulator, stepped tick by tick so CPU inference cannot trip the latency alarm. It checks that
the real segmenter and network plug into the skill: a mask from the pointed pixel, cached goal
tokens, real actions decoded and filtered, the visibility head read every decision, a typed
outcome.
"""

import importlib.util

import cv2
import pytest

from rsg.bodies.sim.testkit import flat_world, place_player, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.motor import MotorConfig
from rsg.policy_rocket.loader import ROCKET3_CKPT, SAM2_CKPT
from rsg.policy_rocket.policy import RocketPolicy
from rsg.policy_rocket.skills import RocketInteractSkill
from rsg.policy_vpt.testing import StaticFrameSource

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        any(importlib.util.find_spec(m) is None for m in ("torch", "timm", "sam2")) or not (ROCKET3_CKPT.is_file() and SAM2_CKPT.is_file()),
        reason="needs torch, timm, sam2 and models/rocket3 + models/sam2",
    ),
]


class Ticker:
    def __init__(self, body):
        self.body = body

    async def freeze(self):
        pass

    async def step(self, n):
        await self.body.wait_ticks(n)

    async def unfreeze(self):
        pass


@pytest.fixture(scope="module")
def policy():
    p = RocketPolicy(device="cpu", deterministic=True)
    p.load()
    yield p
    p.close()


async def test_real_models_drive_the_skill_to_a_typed_outcome(policy, harness):
    from rsg.policy_rocket.bench import synthetic_frame

    rgb, (cx, cy), _truth = synthetic_frame(360, 640, seed=3)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    w = flat_world(seed=1, half=20)
    place_player(w, 0.5, 70.0, 0.5)
    for dy in range(4):
        set_block(w, 0, 70 + dy, 2, "minecraft:oak_log")
    h = await harness(w)
    skill = RocketInteractSkill(policy, sleep=lambda s: None)
    params = {"interaction": "mine", "target_pixel": [cx, cy], "blocks": ["minecraft:*_log"], "items": ["minecraft:*_log"], "max_ticks": 20, "chunk_ticks": 2}
    out = await h.run_skill(skill, params, frame_source=StaticFrameSource(bgr), motor_config=MotorConfig(fov_deg=70.0), tick_stepper=Ticker(h.body))
    rk = skill.stats["rocket"]
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.FAILED, OutcomeStatus.PARTIAL), out
    assert out.reason in ("core.ok", "policy.budget_exhausted"), (out.reason, out.detail)
    assert rk["goal"]["mask_score"] > 0.5 and rk["goal"]["point_in_mask"] is True and 0 < rk["goal"]["mask_frac"] < 0.2
    assert rk["visibility"]["n"] == skill.stats["steps"] > 0 and 0.0 <= rk["visibility"]["min"] <= 1.0
    assert skill.stats["mode"] == "tick_stepped" and skill.stats["ticks"] == 20
