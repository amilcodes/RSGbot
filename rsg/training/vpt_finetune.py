"""VPT fine-tuning with a KL penalty to the pretrained prior (Track B).

Plan (design report, "Training the motor layer"): start from the OpenAI VPT foundation
weights (MIT), behaviour-clone on teacher-distilled, DAgger, IDM-labelled and human segment
data, then reinforcement-learn skill by skill in practice scenarios scored by the privileged
oracle, always with a KL penalty that keeps the policy near its pretrained prior (VPT's
authors found fine-tuning stalls without it). Synchronous stepping (TRAINING only) lets the
learner run slower than real time.

Offline and tested here, as numpy reference implementations of the losses the torch trainer
must reproduce:

* :func:`kl_bernoulli`, :func:`kl_categorical`, :func:`policy_kl` over the factorised head
  (independent buttons + one categorical per camera axis, ``rsg.training.actions``);
* :func:`bc_nll`: negative log-likelihood of target actions;
* :func:`ppo_kl_objective`: the clipped PPO surrogate minus the KL-to-prior penalty;
* :class:`KlSchedule`: the decaying penalty coefficient.

Not runnable here: :class:`VptFineTuner` (``@placeholder``; needs torch, the VPT model code
and ``models.vpt_weights_path``), whose methods are ``@untested``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import placeholder, untested
from rsg.core.body import KeyState
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.latency import MAX_ACTION_CHUNK_TICKS

from .actions import ActionSpace, PolicyAction
from .episodes import EpisodeReader
from .torch_models import require_torch

COMPONENT = "training.vpt_finetune"
ENABLE_HINT = (
    "download the OpenAI VPT foundation weights (MIT) and set models.vpt_weights_path "
    "(RSG__MODELS__VPT_WEIGHTS_PATH); install torch and the VPT model code (github.com/openai/Video-Pre-Training)"
)
EPS = 1e-8


@dataclass(frozen=True)
class FactoredPolicyOutput:
    """Action distribution of the factorised head for N samples.

    ``button_probs``: (N, n_buttons) press probabilities; ``camera_probs``: (N, 2, n_bins)
    yaw and pitch bin distributions.
    """

    button_probs: np.ndarray
    camera_probs: np.ndarray

    def __post_init__(self) -> None:
        b = np.asarray(self.button_probs, dtype=np.float64)
        c = np.asarray(self.camera_probs, dtype=np.float64)
        if b.ndim != 2 or c.ndim != 3 or c.shape[1] != 2 or b.shape[0] != c.shape[0]:
            raise ValueError("expected button_probs (N, B) and camera_probs (N, 2, K)")
        if np.any((b < 0) | (b > 1)) or np.any(c < 0):
            raise ValueError("probabilities must be non-negative (buttons within [0, 1])")
        if not np.allclose(c.sum(axis=-1), 1.0, atol=1e-6):
            raise ValueError("camera bins must sum to 1 per axis")
        object.__setattr__(self, "button_probs", b)
        object.__setattr__(self, "camera_probs", c)

    @property
    def n(self) -> int:
        return int(self.button_probs.shape[0])

    def log_prob(self, buttons: np.ndarray, camera: np.ndarray) -> np.ndarray:
        """log pi(a) per sample for encoded actions ``buttons`` (N, B) and ``camera`` (N, 2)."""
        bt = np.asarray(buttons, dtype=np.float64)
        ci = np.asarray(camera, dtype=np.int64)
        p = np.clip(self.button_probs, EPS, 1 - EPS)
        lb = np.sum(bt * np.log(p) + (1 - bt) * np.log(1 - p), axis=1)
        rows = np.arange(self.n)
        lc = np.log(np.clip(self.camera_probs[rows, 0, ci[:, 0]], EPS, 1.0)) + np.log(np.clip(self.camera_probs[rows, 1, ci[:, 1]], EPS, 1.0))
        return lb + lc


def kl_bernoulli(p: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Elementwise KL(Bern(p) || Bern(q))."""
    p = np.clip(np.asarray(p, dtype=np.float64), EPS, 1 - EPS)
    q = np.clip(np.asarray(q, dtype=np.float64), EPS, 1 - EPS)
    return p * np.log(p / q) + (1 - p) * np.log((1 - p) / (1 - q))


def kl_categorical(p: np.ndarray, q: np.ndarray, axis: int = -1) -> np.ndarray:
    """KL(p || q) along ``axis`` (terms with p = 0 contribute 0)."""
    p = np.asarray(p, dtype=np.float64)
    q = np.clip(np.asarray(q, dtype=np.float64), EPS, 1.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        terms = np.where(p > 0, p * np.log(np.clip(p, EPS, 1.0) / q), 0.0)
    return terms.sum(axis=axis)


def policy_kl(student: FactoredPolicyOutput, prior: FactoredPolicyOutput) -> np.ndarray:
    """Per-sample KL(student || prior) over the factorised head (sum of factor KLs)."""
    if student.button_probs.shape != prior.button_probs.shape or student.camera_probs.shape != prior.camera_probs.shape:
        raise ValueError("student and prior heads differ in shape")
    kb = kl_bernoulli(student.button_probs, prior.button_probs).sum(axis=1)
    kc = kl_categorical(student.camera_probs, prior.camera_probs, axis=-1).sum(axis=1)
    return kb + kc


def bc_nll(output: FactoredPolicyOutput, targets: Sequence[PolicyAction], space: ActionSpace | None = None, weights: np.ndarray | None = None) -> float:
    """Weighted mean negative log-likelihood of target actions (behaviour cloning loss)."""
    space = space or ActionSpace()
    if len(targets) != output.n:
        raise ValueError("one target per sample")
    b, c = space.encode_arrays(list(targets))
    nll = -output.log_prob(b, c)
    if weights is None:
        return float(nll.mean())
    w = np.asarray(weights, dtype=np.float64)
    if w.shape != nll.shape or w.sum() <= 0:
        raise ValueError("weights must match the batch and sum to a positive value")
    return float((w * nll).sum() / w.sum())


def ppo_kl_objective(
    logp_new: np.ndarray,
    logp_old: np.ndarray,
    advantages: np.ndarray,
    kl_to_prior: np.ndarray,
    kl_coef: float,
    clip: float = 0.2,
) -> float:
    """Mean clipped PPO surrogate minus ``kl_coef`` * KL to the prior (to be MAXIMISED)."""
    ratio = np.exp(np.asarray(logp_new, dtype=np.float64) - np.asarray(logp_old, dtype=np.float64))
    adv = np.asarray(advantages, dtype=np.float64)
    surr = np.minimum(ratio * adv, np.clip(ratio, 1 - clip, 1 + clip) * adv)
    return float(np.mean(surr - kl_coef * np.asarray(kl_to_prior, dtype=np.float64)))


class KlSchedule(BaseModel):
    """KL-to-prior coefficient per training iteration (geometric decay to a floor).

    Defaults are this project's starting point, to be tuned; they are not taken from the VPT paper.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    coef0: float = Field(default=0.2, ge=0.0)
    decay: float = Field(default=0.995, gt=0.0, le=1.0)
    floor: float = Field(default=0.0, ge=0.0)

    def coef(self, iteration: int) -> float:
        if iteration < 0:
            raise ValueError("iteration must be >= 0")
        return max(self.floor, self.coef0 * self.decay**iteration)


class VptFinetuneConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["bc", "rl"] = "bc"
    lr: float = Field(default=1e-5, gt=0)
    batch_size: int = Field(default=16, ge=1)
    epochs: int = Field(default=1, ge=1)
    chunk_ticks: int = Field(default=1, ge=1, le=MAX_ACTION_CHUNK_TICKS)
    kl: KlSchedule = Field(default_factory=KlSchedule)
    ppo_clip: float = Field(default=0.2, gt=0, lt=1)
    gamma: float = Field(default=0.999, gt=0, le=1)
    device: str = "cuda"
    out_path: Path | None = None


def resolve_vpt_weights(settings: Settings) -> Path:
    """The VPT foundation weights path, or NotConfigured."""
    w = settings.models.vpt_weights_path
    if w is None or not Path(w).exists():
        raise NotConfigured(COMPONENT, ENABLE_HINT, env_var="RSG__MODELS__VPT_WEIGHTS_PATH", config_key="models.vpt_weights_path", doc="docs/ENABLING.md#vpt-policy")
    return Path(w)


# --- VPT action dictionaries (MineRL convention) ---------------------------------------------------------

VPT_BUTTON_KEYS: dict[str, str] = {
    "forward": "forward",
    "back": "back",
    "left": "left",
    "right": "right",
    "jump": "jump",
    "sneak": "sneak",
    "sprint": "sprint",
    "attack": "attack",
    "use": "use",
    "drop": "drop",
    "swap_offhand": "swapHands",
    "inventory": "inventory",
}
"""Our button name -> the VPT / MineRL action-dict key."""

VPT_IGNORED_KEYS: frozenset[str] = frozenset({"pickItem"})
"""VPT keys with no survival use; dropped (and reported) when converting a VPT action."""


def to_vpt_action(action: PolicyAction) -> dict[str, Any]:
    """PolicyAction -> VPT/MineRL env action dict.

    MineRL's ``camera`` is ``[d_pitch, d_yaw]`` in degrees with positive pitch looking down
    and positive yaw turning right, the same senses as our F3 deltas; only the order differs.
    """
    keys = action.keys.model_dump()
    out: dict[str, Any] = {}
    for ours, theirs in VPT_BUTTON_KEYS.items():
        v = keys[ours] if ours in keys else getattr(action, ours)  # movement keys, then the press fields
        out[theirs] = int(bool(v))
    for i in range(9):
        out[f"hotbar.{i + 1}"] = int(action.hotbar == i)
    out["ESC"] = 0
    out["pickItem"] = 0
    out["camera"] = np.asarray([action.d_pitch, action.d_yaw], dtype=np.float64)
    return out


def from_vpt_action(vpt: dict[str, Any]) -> tuple[PolicyAction, tuple[str, ...]]:
    """VPT/MineRL env action dict -> (PolicyAction, ignored keys that were pressed).

    ``ESC`` is refused: pausing is the PauseController's alone, never a policy output.
    """
    if int(np.asarray(vpt.get("ESC", 0)).reshape(-1)[0]) != 0:
        raise ValueError("a policy may not press ESC (pausing belongs to the PauseController)")
    pressed = {k: bool(int(np.asarray(vpt.get(k, 0)).reshape(-1)[0])) for k in list(VPT_BUTTON_KEYS.values()) + [f"hotbar.{i}" for i in range(1, 10)]}
    ignored = tuple(sorted(k for k in VPT_IGNORED_KEYS if int(np.asarray(vpt.get(k, 0)).reshape(-1)[0]) != 0))
    cam = np.asarray(vpt.get("camera", [0.0, 0.0]), dtype=np.float64).reshape(-1)
    if cam.shape[0] != 2:
        raise ValueError("VPT camera is [d_pitch, d_yaw]")
    hot = next((i for i in range(9) if pressed[f"hotbar.{i + 1}"]), None)
    act = PolicyAction(
        keys=KeyState(**{k: pressed[VPT_BUTTON_KEYS[k]] for k in ("forward", "back", "left", "right", "jump", "sneak", "sprint", "attack", "use")}),
        camera=(float(cam[1]), float(cam[0])),
        hotbar=hot,
        drop=pressed["drop"],
        swap_offhand=pressed["swapHands"],
        inventory=pressed["inventory"],
    )
    return act, ignored


@placeholder(COMPONENT, ENABLE_HINT)
class VptFineTuner:
    """Fine-tunes VPT on episodes (BC) with a KL penalty to the frozen pretrained prior.

    Needs ``models.vpt_weights_path`` (the ``.weights`` file; the matching ``.model`` file with
    the policy kwargs must sit next to it), torch, and the VPT repository on ``PYTHONPATH``
    (its ``agent`` module). Every method that touches them is ``@untested``.

    The agent is built without an environment: ``MineRLAgent.__init__`` calls
    ``validate_env(env)``, which needs a live MineRL env, so :meth:`_build_agent` constructs
    the object with ``MineRLAgent.__new__`` and sets exactly the attributes its ``__init__``
    sets (action mapper, action transformer, ``MinecraftAgentPolicy``, hidden state), using
    the symbols the VPT ``agent`` module itself imports. Check against the installed VPT
    revision when enabling (docs/modules/training.md, "Enabling").
    """

    def __init__(self, settings: Settings, config: VptFinetuneConfig | None = None) -> None:
        self.weights = resolve_vpt_weights(settings)  # raises NotConfigured without weights
        self.model_file = self.weights.with_suffix(".model")
        if not self.model_file.exists():
            raise NotConfigured(COMPONENT, f"VPT model file {self.model_file} (policy kwargs) must sit next to the weights")
        self.config = config or VptFinetuneConfig()
        self._torch = require_torch(COMPONENT)
        try:
            import agent as vpt_agent  # type: ignore[import-not-found]  # noqa: PLC0415 - VPT repository module
        except ImportError as exc:
            raise NotConfigured(COMPONENT, "put the VPT repository (github.com/openai/Video-Pre-Training) on PYTHONPATH") from exc
        self._vpt = vpt_agent
        self._agent: Any = None
        self._prior: Any = None

    @untested("needs torch, VPT weights and the VPT repository")
    def load(self) -> None:
        """Load the agent to train and a frozen copy as the KL prior."""
        import pickle  # noqa: PLC0415

        with self.model_file.open("rb") as fh:
            spec = pickle.load(fh)
        kwargs = spec["model"]["args"]["net"]["args"]
        pi_head = spec["model"]["args"]["pi_head_opts"]
        pi_head["temperature"] = float(pi_head.get("temperature", 1.0))
        self._agent = self._build_agent(kwargs, pi_head)
        self._agent.load_weights(str(self.weights))
        self._prior = self._build_agent(kwargs, pi_head)
        self._prior.load_weights(str(self.weights))
        for p in self._prior.policy.parameters():
            p.requires_grad_(False)

    @untested("needs torch and the VPT repository; mirrors agent.MineRLAgent.__init__ minus validate_env")
    def _build_agent(self, policy_kwargs: dict[str, Any], pi_head_kwargs: dict[str, Any]) -> Any:
        """A ``MineRLAgent`` without a MineRL env (its constructor validates a live env)."""
        torch = self._torch
        vpt = self._vpt
        agent = vpt.MineRLAgent.__new__(vpt.MineRLAgent)
        agent.device = torch.device(self.config.device)
        agent.action_mapper = vpt.CameraHierarchicalMapping(n_camera_bins=11)
        action_space = vpt.DictType(**agent.action_mapper.get_action_space_update())
        agent.action_transformer = vpt.ActionTransformer(**vpt.ACTION_TRANSFORMER_KWARGS)
        agent.policy = vpt.MinecraftAgentPolicy(
            policy_kwargs=policy_kwargs, pi_head_kwargs=pi_head_kwargs, action_space=action_space
        ).to(agent.device)
        agent.hidden_state = agent.policy.initial_state(1)
        agent._dummy_first = torch.from_numpy(np.array((False,))).to(agent.device)
        return agent

    @untested("needs torch, VPT weights and the VPT repository")
    def train_bc(self, readers: Sequence[EpisodeReader], *, steps: int, seed: int = 0) -> Path:
        """Behaviour cloning on episode targets (single-step context) with the KL-to-prior penalty."""
        torch = self._torch
        if self.config.out_path is None:
            raise NotConfigured(COMPONENT, "set VptFinetuneConfig.out_path")
        if self._agent is None:
            self.load()
        from .episodes import SegmentWeights, sample_steps  # noqa: PLC0415

        rng = np.random.default_rng(seed)
        by_id = {r.episode_id: r for r in readers}
        policy, prior = self._agent.policy, self._prior.policy
        opt = torch.optim.AdamW(policy.parameters(), lr=self.config.lr)
        for it in range(steps):
            batch = sample_steps(readers, SegmentWeights(), self.config.batch_size, rng)
            opt.zero_grad()
            for eid, idx in batch:
                r = by_id[eid]
                st = r.steps()[idx]
                if st.target is None or st.frame is None:
                    continue
                frame = r.frame(st)[..., ::-1]  # BGR -> RGB
                obs = self._agent._env_obs_to_agent({"pov": frame})
                act = self._agent._env_action_to_agent(to_vpt_action(st.target), to_torch=True, check_if_null=False)
                first = torch.from_numpy(np.array((False,))).to(self.config.device)
                state = policy.initial_state(1)
                pi, _, _ = policy.get_output_for_observation(obs, state, first)  # (pd, vpred, state_out)
                with torch.no_grad():
                    pi0, _, _ = prior.get_output_for_observation(obs, prior.initial_state(1), first)
                logp = policy.get_logprob_of_action(pi, act)
                kl = policy.pi_head.kl_divergence(pi, pi0)
                loss = (-logp + self.config.kl.coef(it) * kl).mean() / len(batch)
                loss.backward()
            opt.step()
        torch.save(policy.state_dict(), str(self.config.out_path))
        return self.config.out_path
