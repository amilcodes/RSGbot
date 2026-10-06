"""Load ROCKET-3 (``models/rocket3/rocket3.ckpt``) and SAM 2.1-tiny (``models/sam2/``).

Both checkpoints are read with ``torch.load(weights_only=True)`` (tensors and plain
containers only). Reuses :class:`rsg.policy_vpt.loader.LoadReport` and ``pick_device``.
"""

from __future__ import annotations

import time
from pathlib import Path

from rsg.policy_vpt.loader import LoadReport, pick_device
from rsg.policy_vpt.vendor import MODELS_DIR

from .model import DEFAULT_CONFIG, build_rocket3_class

ROCKET3_CKPT = MODELS_DIR / "rocket3" / "rocket3.ckpt"
SAM2_CKPT = MODELS_DIR / "sam2" / "sam2.1_hiera_tiny.pt"
SAM2_CONFIG = "configs/sam2.1/sam2.1_hiera_t.yaml"  # shipped inside the sam2 package


def _rocket_state_dict(path: Path):
    import torch  # noqa: PLC0415

    ck = torch.load(str(path), map_location="cpu", weights_only=True)
    config = dict(DEFAULT_CONFIG)
    if "state_dict" in ck:  # MineStudio training checkpoint
        config.update(dict(ck.get("hyper_parameters", {}).get("model", {})))
        ck = ck["state_dict"]
    sd = {k.removeprefix("mine_policy."): v for k, v in ck.items()}
    if "view_cls_tokens" not in sd:
        raise ValueError(f"{path}: not a ROCKET-3 state dict")
    tok = sd["view_cls_tokens"]
    config.update(hiddim=tok.shape[-1], num_view_tokens=tok.shape[1], use_prev_action=any(k.startswith("action_embedding_layer.") for k in sd))
    return sd, config


def build_rocket3(ckpt: Path | str = ROCKET3_CKPT, device: str | None = None, *, temperature: float = 1.0):
    """Return (policy, report). Strict load: every checkpoint tensor must find its parameter."""
    import torch  # noqa: PLC0415

    device = pick_device(device)
    t0 = time.perf_counter()
    sd, config = _rocket_state_dict(Path(ckpt))
    known = {k: config[k] for k in DEFAULT_CONFIG}
    Policy = build_rocket3_class()
    policy = Policy(**known, temperature=temperature)
    res = policy.load_state_dict(sd, strict=True)
    policy = policy.to(device).eval()
    for p in policy.parameters():
        p.requires_grad_(False)
    return policy, LoadReport(
        name=Path(ckpt).name,
        device=device,
        params=sum(p.numel() for p in policy.parameters()),
        missing_keys=list(res.missing_keys),
        unexpected_keys=list(res.unexpected_keys),
        load_seconds=time.perf_counter() - t0,
        extra={"config": known, "tensors": len(sd), "torch": torch.__version__},
    )


def build_sam2_predictor(ckpt: Path | str = SAM2_CKPT, device: str | None = None):
    """SAM 2.1 hiera-tiny image predictor (``sam2.sam2_image_predictor.SAM2ImagePredictor``)."""
    from sam2.build_sam import build_sam2  # noqa: PLC0415
    from sam2.sam2_image_predictor import SAM2ImagePredictor  # noqa: PLC0415

    device = pick_device(device)
    t0 = time.perf_counter()
    model = build_sam2(SAM2_CONFIG, str(ckpt), device=device, mode="eval")
    predictor = SAM2ImagePredictor(model)
    return predictor, LoadReport(
        name=Path(ckpt).name,
        device=device,
        params=sum(p.numel() for p in model.parameters()),
        missing_keys=[],  # build_sam2 raises on any missing/unexpected key
        unexpected_keys=[],
        load_seconds=time.perf_counter() - t0,
    )
