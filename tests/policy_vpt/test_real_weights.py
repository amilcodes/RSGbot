"""The real VPT 1x network through the whole stack (skipped without torch or models/vpt).

Not a capability test: the frames are static and the world is the simulator. It checks that
real model output decodes, passes the safety wrapper and drives a skill to a typed outcome."""

import importlib.util

import numpy as np
import pytest

from rsg.bodies.sim.testkit import flat_world
from rsg.core.outcome import OutcomeStatus
from rsg.motor import MotorConfig
from rsg.policy_vpt.model import ModelSpec
from rsg.policy_vpt.policy import NativeVptPolicy
from rsg.policy_vpt.skills import TASKS, LearnedTaskSkill
from rsg.policy_vpt.testing import StaticFrameSource
from rsg.policy_vpt.vendor import MODELS_DIR

W = MODELS_DIR / "vpt" / "foundation-model-1x.weights"
M = MODELS_DIR / "vpt" / "foundation-model-1x.model"
pytestmark = pytest.mark.skipif(importlib.util.find_spec("torch") is None or not (W.is_file() and M.is_file()), reason="needs torch and models/vpt/foundation-model-1x.*")


@pytest.fixture(scope="module")
def policy():
    p = NativeVptPolicy(ModelSpec(kind="vpt", weights_file=W, model_file=M, device="cpu", seed=0))
    p.load()
    yield p
    p.close()


async def test_real_model_decides(policy):
    await policy.reset("explore")
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (360, 640, 3), dtype=np.uint8)
    for _ in range(3):
        d = await policy.decide(img)
        assert d.factored["buttons"].shape == (20,) and d.factored["camera"].shape == (2,)
        assert abs(d.action.d_yaw) <= 10.0 and abs(d.action.d_pitch) <= 10.0
        assert not d.action.swap_offhand and d.infer_ms > 0


async def test_real_model_drives_a_skill_to_a_typed_outcome(policy, harness):
    h = await harness(flat_world(seed=1, half=30))
    skill = LearnedTaskSkill(policy, next(t for t in TASKS if t.name == "policy.explore"), sleep=lambda s: None)
    out = await h.run_skill(skill, {"max_ticks": 40, "distance": 64}, frame_source=StaticFrameSource(), motor_config=MotorConfig(fov_deg=70.0))
    assert out.status in (OutcomeStatus.FAILED, OutcomeStatus.PARTIAL, OutcomeStatus.SUCCEEDED)
    assert skill.stats["steps"] > 0 and skill.stats["ticks"] <= 40 and skill.stats["infer_ms"]["n"] == skill.stats["steps"]
