"""Build VPT / STEVE-1 policies and the STEVE-1 prior from the files in ``models/``.

* VPT: the vendored ``vpt_lib.policy.MinecraftAgentPolicy`` built from a ``.model`` file's
  args (read by :mod:`rsg.policy_vpt.model_file`) with ``.weights`` loaded through
  ``torch.load(weights_only=True)`` (no arbitrary unpickling).
* STEVE-1: :class:`ConditionedVptNet` -- our own re-implementation (STEVE-1 has no licence,
  so its code is not vendored) of the one architectural change described in the paper
  (arXiv 2306.00937): a ``Linear(512 -> hidsize)`` of the MineCLIP goal embedding added to
  the image latent before the transformer. Classifier-free guidance runs a batch of two
  (goal, zero embedding), each with its own recurrent state, and mixes the logits as
  ``(1 + s) * cond - s * uncond``.
* Prior: :class:`TextToVisualPrior`, a conditional VAE decoder with the parameter layout of
  STEVE-1's ``steve1_prior.pt`` (512-d, latent 512). At inference z ~ N(0, I).

torch is imported lazily inside functions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .model_file import read_model_args
from .vendor import MODELS_DIR, ensure_vendor_path

AGENT_RESOLUTION = (128, 128)
N_CAMERA_BINS = 11
MINECLIP_DIM = 512


def pick_device(prefer: str | None = None) -> str:
    import torch  # noqa: PLC0415

    if prefer:
        return prefer
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def preprocess_frame(frame: np.ndarray, *, bgr: bool = True, crop_16_9: bool = False) -> np.ndarray:
    """Game frame -> (128, 128, 3) uint8 RGB, resized with INTER_LINEAR as VPT requires
    (kept for the bench; :func:`rsg.policy_vpt.preprocess.to_agent_rgb` is the full version)."""
    from .preprocess import PreprocessConfig, to_agent_rgb  # noqa: PLC0415

    return to_agent_rgb(frame, PreprocessConfig(aspect="crop_16_9" if crop_16_9 else "squash", bgr=bgr, title_bar_px=0))


def _action_space():
    ensure_vendor_path()
    from vpt_lib.action_mapping import CameraHierarchicalMapping  # noqa: PLC0415
    from vpt_lib.gym3_types import DictType  # noqa: PLC0415

    mapper = CameraHierarchicalMapping(n_camera_bins=N_CAMERA_BINS)
    return mapper, DictType(**mapper.get_action_space_update())


@dataclass
class LoadReport:
    name: str
    device: str
    params: int
    missing_keys: list[str]
    unexpected_keys: list[str]
    load_seconds: float
    extra: dict[str, Any] = field(default_factory=dict)


def _load_state_dict(path: Path):
    import torch  # noqa: PLC0415

    # weights_only=True: tensors and plain containers only; never falls back to full pickle.
    return torch.load(str(path), map_location="cpu", weights_only=True)


def build_vpt(model_file: Path | str, weights_file: Path | str, device: str | None = None):
    """Return (policy, mapper, report) for a plain VPT checkpoint."""
    import torch  # noqa: PLC0415

    ensure_vendor_path()
    from vpt_lib.policy import MinecraftAgentPolicy  # noqa: PLC0415
    from vpt_lib.torch_util import set_default_torch_device  # noqa: PLC0415

    device = pick_device(device)
    set_default_torch_device(device)
    t0 = time.perf_counter()
    args = read_model_args(model_file)
    mapper, space = _action_space()
    policy = MinecraftAgentPolicy(action_space=space, policy_kwargs=args["policy_kwargs"], pi_head_kwargs=args["pi_head_kwargs"])
    sd = _load_state_dict(Path(weights_file))
    res = policy.load_state_dict(sd, strict=False)
    policy = policy.to(device).eval()
    report = LoadReport(
        name=Path(weights_file).name,
        device=device,
        params=sum(p.numel() for p in policy.parameters()),
        missing_keys=list(res.missing_keys),
        unexpected_keys=list(res.unexpected_keys),
        load_seconds=time.perf_counter() - t0,
        extra={"hidsize": args["policy_kwargs"]["hidsize"], "temperature": args["pi_head_kwargs"]["temperature"], "torch": torch.__version__},
    )
    return policy, mapper, report


def _conditioned_classes():
    """Define the STEVE-1-style conditioned policy on top of the vendored VPT classes."""
    import torch as th  # noqa: PLC0415
    from torch.nn import functional as F  # noqa: PLC0415

    ensure_vendor_path()
    from vpt_lib.policy import MinecraftAgentPolicy, MinecraftPolicy  # noqa: PLC0415
    from vpt_lib.tree_util import tree_map  # noqa: PLC0415

    class ConditionedVptNet(MinecraftPolicy):
        """VPT trunk plus a goal-embedding projection added to the image latent."""

        def __init__(self, goal_dim: int = MINECLIP_DIM, **kwargs):
            super().__init__(**kwargs)
            # Parameter name matches the published STEVE-1 checkpoint layout.
            self.mineclip_embed_linear = th.nn.Linear(goal_dim, self.hidsize)

        def forward(self, ob, state_in, context):
            b, t = ob["img"].shape[:2]
            first = context["first"].bool()
            x = self.img_process(self.img_preprocess(ob["img"]))
            goal = self.mineclip_embed_linear(ob["mineclip_embed"].reshape(b * t, -1)).reshape(b, t, -1)
            x = x + goal
            if self.pre_lstm_ln is not None:
                x = self.pre_lstm_ln(x)
            x, state_out = self.recurrent_layer(x, first, state_in)
            x = F.relu(x, inplace=False)
            x = self.final_ln(self.lastlayer(x))
            return (x, x), state_out

    class ConditionedAgentPolicy(MinecraftAgentPolicy):
        def __init__(self, action_space, policy_kwargs, pi_head_kwargs):
            th.nn.Module.__init__(self)
            self.net = ConditionedVptNet(**policy_kwargs)
            self.action_space = action_space
            self.value_head = self.make_value_head(self.net.output_latent_size())
            self.pi_head = self.make_action_head(self.net.output_latent_size(), **pi_head_kwargs)

        @th.no_grad()
        def guided_logits(self, img, goal, first, state_in, cond_scale: float):
            """img (1,H,W,3) uint8, goal (1,512) float -> (mixed pd dict, state_out).

            ``state_in`` must be ``initial_state(2)`` (row 0 conditional, row 1 unconditional).
            """
            obs = {"img": th.cat([img, img], 0), "mineclip_embed": th.cat([goal, th.zeros_like(goal)], 0)}
            obs = tree_map(lambda x: x.unsqueeze(1), obs)
            first2 = th.cat([first, first], 0).unsqueeze(1)
            (pd, _v, _), state_out = self(obs=obs, first=first2, state_in=state_in)
            pd = tree_map(lambda x: ((1 + cond_scale) * x[0] - cond_scale * x[1]).unsqueeze(0), pd)
            return pd, state_out

    return ConditionedVptNet, ConditionedAgentPolicy


def build_steve1(model_file: Path | str, weights_file: Path | str, device: str | None = None):
    ensure_vendor_path()
    from vpt_lib.torch_util import set_default_torch_device  # noqa: PLC0415

    device = pick_device(device)
    set_default_torch_device(device)
    t0 = time.perf_counter()
    args = read_model_args(model_file)
    mapper, space = _action_space()
    _, ConditionedAgentPolicy = _conditioned_classes()
    policy = ConditionedAgentPolicy(action_space=space, policy_kwargs=args["policy_kwargs"], pi_head_kwargs=args["pi_head_kwargs"])
    sd = _load_state_dict(Path(weights_file))
    res = policy.load_state_dict(sd, strict=False)
    policy = policy.to(device).eval()
    report = LoadReport(
        name=Path(weights_file).name,
        device=device,
        params=sum(p.numel() for p in policy.parameters()),
        missing_keys=list(res.missing_keys),
        unexpected_keys=list(res.unexpected_keys),
        load_seconds=time.perf_counter() - t0,
        extra={"hidsize": args["policy_kwargs"]["hidsize"], "temperature": args["pi_head_kwargs"]["temperature"]},
    )
    return policy, mapper, report


def build_prior(prior_file: Path | str, device: str | None = None):
    import torch  # noqa: PLC0415

    device = pick_device(device)

    class TextToVisualPrior(torch.nn.Module):
        """Conditional-VAE text->visual embedding prior (decoder used at inference)."""

        def __init__(self, dim: int = 512, hidden: int = 512, latent: int = 512):
            super().__init__()
            self.latent_dim = latent

            def block(i: int, o: int):
                return [torch.nn.Linear(i, hidden), torch.nn.LayerNorm(hidden), torch.nn.ReLU(), torch.nn.Linear(hidden, hidden), torch.nn.LayerNorm(hidden), torch.nn.ReLU(), torch.nn.Linear(hidden, o)]

            self.encoder = torch.nn.Sequential(*block(dim * 2, 2 * latent))
            self.decoder = torch.nn.Sequential(*block(latent + dim, dim))

        @torch.no_grad()
        def forward(self, text_embed, deterministic: bool = False):
            z = torch.zeros(text_embed.shape[0], self.latent_dim, device=text_embed.device)
            if not deterministic:
                z = torch.randn_like(z)
            return self.decoder(torch.cat([z, text_embed], dim=1))

    t0 = time.perf_counter()
    prior = TextToVisualPrior()
    sd = _load_state_dict(Path(prior_file))
    res = prior.load_state_dict(sd, strict=True)
    prior = prior.to(device).eval()
    return prior, LoadReport(
        name=Path(prior_file).name,
        device=device,
        params=sum(p.numel() for p in prior.parameters()),
        missing_keys=list(res.missing_keys),
        unexpected_keys=list(res.unexpected_keys),
        load_seconds=time.perf_counter() - t0,
    )


def default_paths(models_dir: Path = MODELS_DIR) -> dict[str, Path]:
    v, s = models_dir / "vpt", models_dir / "steve1"
    return {
        "1x.model": v / "foundation-model-1x.model",
        "1x.weights": v / "foundation-model-1x.weights",
        "2x.model": v / "2x.model",
        "rl-early-game-2x.weights": v / "rl-from-early-game-2x.weights",
        "rl-foundation-2x.weights": v / "rl-from-foundation-2x.weights",
        "steve1.weights": s / "steve1.weights",
        "steve1_prior.pt": s / "steve1_prior.pt",
        "mineclip": models_dir / "mineclip" / "attn.pth",
    }


# MineCLIP configuration used by STEVE-1 (arch/adapter/pool/resolution of attn.pth).
MINECLIP_CFG = {
    "arch": "vit_base_p16_fz.v2.t2",
    "hidden_dim": 512,
    "image_feature_dim": 512,
    "mlp_adapter_spec": "v0-2.t0",
    "pool_type": "attn.d2.nh8.glusw",
    "resolution": (160, 256),
}
MINECLIP_MD5 = "b5ece9198337cfd117a3bfbd921e56da"


def build_mineclip(ckpt_file: Path | str, device: str | None = None):
    """MineCLIP (vision + temporal pooling; text needs the unapproved tokenizer)."""
    import torch  # noqa: PLC0415

    ensure_vendor_path()
    from mineclip import MineCLIP  # noqa: PLC0415

    device = pick_device(device)
    t0 = time.perf_counter()
    model = MineCLIP(**MINECLIP_CFG)
    ck = torch.load(str(ckpt_file), map_location="cpu", weights_only=True)
    sd = {k[len("model.") :]: v for k, v in ck["state_dict"].items() if k.startswith("model.")}
    res = model.load_state_dict(sd, strict=True)
    model = model.to(device).eval()
    return model, LoadReport(
        name=Path(ckpt_file).name,
        device=device,
        params=sum(p.numel() for p in model.parameters()),
        missing_keys=list(res.missing_keys),
        unexpected_keys=list(res.unexpected_keys),
        load_seconds=time.perf_counter() - t0,
    )
