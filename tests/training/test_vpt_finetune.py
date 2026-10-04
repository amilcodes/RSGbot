"""KL-to-prior losses (numpy references), VPT action dicts and the fine-tuner placeholder."""

import importlib.util
import math

import numpy as np
import pytest
from pydantic import ValidationError

from rsg.core.body import KeyState
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.training.actions import ActionSpace, PolicyAction
from rsg.training.vpt_finetune import (
    FactoredPolicyOutput,
    KlSchedule,
    VptFinetuneConfig,
    VptFineTuner,
    bc_nll,
    from_vpt_action,
    kl_bernoulli,
    kl_categorical,
    policy_kl,
    ppo_kl_objective,
    to_vpt_action,
)

SPACE = ActionSpace()
NB, NK = SPACE.n_buttons, SPACE.camera.n_bins


def _uniform(n: int = 1) -> FactoredPolicyOutput:
    return FactoredPolicyOutput(np.full((n, NB), 0.5), np.full((n, 2, NK), 1.0 / NK))


def _peaked(action: PolicyAction, p: float = 0.9) -> FactoredPolicyOutput:
    enc = SPACE.encode(action)
    b = np.where(np.asarray(enc.buttons) == 1, p, 1 - p)[None, :]
    c = np.full((1, 2, NK), (1 - p) / (NK - 1))
    c[0, 0, enc.camera[0]] = p
    c[0, 1, enc.camera[1]] = p
    return FactoredPolicyOutput(b, c)


def test_kl_basics():
    assert kl_bernoulli(np.array([0.3]), np.array([0.3]))[0] == pytest.approx(0.0, abs=1e-12)
    assert kl_bernoulli(np.array([0.5]), np.array([0.25]))[0] == pytest.approx(0.5 * math.log(2) + 0.5 * math.log(0.5 / 0.75))
    p, q = np.array([0.5, 0.5, 0.0]), np.array([0.25, 0.25, 0.5])
    assert kl_categorical(p, q) == pytest.approx(math.log(2))
    rng = np.random.default_rng(0)
    for _ in range(20):
        a, b = rng.dirichlet(np.ones(5)), rng.dirichlet(np.ones(5))
        assert kl_categorical(a, b) >= 0
    u = _uniform(3)
    assert np.allclose(policy_kl(u, u), 0.0)
    pk = policy_kl(_peaked(PolicyAction()), _uniform())
    assert pk.shape == (1,) and pk[0] > 0
    with pytest.raises(ValueError):
        policy_kl(_uniform(1), _uniform(2))


def test_factored_output_validation_and_log_prob():
    with pytest.raises(ValueError):
        FactoredPolicyOutput(np.full((1, NB), 0.5), np.full((1, 2, NK), 0.5))
    with pytest.raises(ValueError):
        FactoredPolicyOutput(np.full((1, NB), 1.5), np.full((1, 2, NK), 1.0 / NK))
    with pytest.raises(ValueError):
        FactoredPolicyOutput(np.full((2, NB), 0.5), np.full((1, 2, NK), 1.0 / NK))
    u = _uniform()
    b, c = SPACE.encode_arrays([PolicyAction()])
    assert u.log_prob(b, c)[0] == pytest.approx(NB * math.log(0.5) + 2 * math.log(1.0 / NK))


def test_bc_nll_prefers_the_target():
    a = PolicyAction(keys=KeyState(forward=True, attack=True), camera=(3.0, 0.0), hotbar=1)
    good = bc_nll(_peaked(a), [a], SPACE)
    bad = bc_nll(_peaked(PolicyAction()), [a], SPACE)
    assert good < bad
    two = FactoredPolicyOutput(
        np.concatenate([_peaked(a).button_probs, _peaked(PolicyAction()).button_probs]),
        np.concatenate([_peaked(a).camera_probs, _peaked(PolicyAction()).camera_probs]),
    )
    weighted = bc_nll(two, [a, a], SPACE, weights=np.array([1.0, 0.0]))
    assert weighted == pytest.approx(good)
    with pytest.raises(ValueError):
        bc_nll(two, [a], SPACE)
    with pytest.raises(ValueError):
        bc_nll(two, [a, a], SPACE, weights=np.array([0.0, 0.0]))


def test_ppo_kl_objective():
    adv = np.array([1.0, -1.0])
    zero = np.zeros(2)
    assert ppo_kl_objective(zero, zero, adv, zero, 0.5) == pytest.approx(0.0)
    # a large ratio on a positive advantage is clipped at 1 + clip
    assert ppo_kl_objective(np.array([math.log(3.0)]), np.array([0.0]), np.array([1.0]), np.zeros(1), 0.0, clip=0.2) == pytest.approx(1.2)
    # the KL penalty is subtracted
    assert ppo_kl_objective(zero, zero, np.array([1.0, 1.0]), np.array([0.2, 0.4]), 0.5) == pytest.approx(1.0 - 0.15)


def test_kl_schedule_and_config():
    s = KlSchedule(coef0=0.2, decay=0.5, floor=0.03)
    assert [s.coef(i) for i in range(4)] == [0.2, 0.1, 0.05, 0.03]
    with pytest.raises(ValueError):
        s.coef(-1)
    with pytest.raises(ValidationError):
        VptFinetuneConfig(chunk_ticks=3)


def test_vpt_action_dict_round_trip():
    a = PolicyAction(keys=KeyState(forward=True, sneak=True, use=True), camera=(4.0, -1.5), hotbar=8, swap_offhand=True)
    d = to_vpt_action(a)
    assert d["forward"] == 1 and d["sneak"] == 1 and d["swapHands"] == 1 and d["hotbar.9"] == 1 and d["hotbar.1"] == 0
    assert d["ESC"] == 0 and list(d["camera"]) == [-1.5, 4.0]  # MineRL order: [pitch, yaw]
    back, ignored = from_vpt_action(d)
    assert back == a and ignored == ()
    d2 = dict(d, pickItem=1)
    assert from_vpt_action(d2)[1] == ("pickItem",)
    with pytest.raises(ValueError):
        from_vpt_action(dict(d, ESC=1))
    with pytest.raises(ValueError):
        from_vpt_action(dict(d, camera=[1.0]))
    sparse, _ = from_vpt_action({"attack": np.array([1]), "camera": np.array([[0.0, 2.0]])})
    assert sparse.keys.attack and sparse.d_yaw == 2.0 and sparse.hotbar is None


def test_fine_tuner_fails_closed(tmp_path):
    with pytest.raises(NotConfigured) as exc:
        VptFineTuner(Settings())
    assert exc.value.config_key == "models.vpt_weights_path"
    w = tmp_path / "foundation-model-1x.weights"
    w.write_bytes(b"x")
    s = Settings.model_validate({"models": {"vpt_weights_path": str(w)}})
    with pytest.raises(NotConfigured, match="model file"):
        VptFineTuner(s)
    (tmp_path / "foundation-model-1x.model").write_bytes(b"x")
    if importlib.util.find_spec("torch") is None:
        with pytest.raises(NotConfigured, match="torch"):
            VptFineTuner(s)
