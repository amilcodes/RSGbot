"""Offline checks for rsg.policy_rocket.

The catalogue test needs nothing; the model tests need torch + timm and the downloaded
checkpoint and skip otherwise.
"""

import numpy as np
import pytest

from rsg.policy_rocket import fetch


def test_catalogue_uses_only_official_hosts():
    for a in fetch.ASSETS:
        assert a.url.startswith(fetch.ALLOWED_PREFIXES), a.name
    rocket = next(a for a in fetch.ASSETS if a.name == "rocket3/rocket3.ckpt")
    assert fetch.ROCKET3_REVISION in rocket.url
    assert rocket.sha256 == "e484da8c417f5fa18767e669222575d8c61ee135e022de3953cad12a226dc259"


def _policy():
    pytest.importorskip("torch")
    pytest.importorskip("timm")
    from rsg.policy_rocket.loader import ROCKET3_CKPT, build_rocket3

    if not ROCKET3_CKPT.exists():
        pytest.skip("rocket3.ckpt not downloaded")
    return build_rocket3(device="cpu")


@pytest.mark.slow
def test_goal_cache_matches_reencoding_every_step():
    import torch

    policy, rep = _policy()
    assert rep.missing_keys == [] and rep.unexpected_keys == []
    rng = np.random.default_rng(0)
    frames = torch.from_numpy(rng.integers(0, 256, (3, 1, 224, 224, 3), dtype=np.uint8))
    goal = torch.from_numpy(rng.integers(0, 256, (1, 224, 224, 3), dtype=np.uint8))
    mask = torch.zeros((1, 224, 224), dtype=torch.uint8)
    mask[:, 60:120, 60:120] = 1
    oid = torch.tensor([2])
    with torch.inference_mode():
        cached = policy.encode_goal(goal, mask, oid)
        s_a = s_b = policy.initial_state(1)
        for i in range(3):
            a, s_a = policy.step(frames[i], cached, s_a)
            b, s_b = policy.step(frames[i], policy.encode_goal(goal, mask, oid), s_b)
            for k in ("buttons", "camera"):
                torch.testing.assert_close(a["pi_logits"][k], b["pi_logits"][k])
