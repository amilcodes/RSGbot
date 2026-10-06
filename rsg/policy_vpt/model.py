"""The model side of the learned controller: which checkpoint, and one recurrent step.

:class:`PolicyModel` is the small protocol the rest of the package uses: ``reset()`` clears the
recurrent state (the transformer's 128-frame memory), ``step(img, first)`` takes one 128x128
RGB uint8 frame and returns VPT's *factored* action (``{"buttons": (20,), "camera": (2,)}``,
see :mod:`rsg.policy_vpt.decode`). :class:`TorchVptModel` runs the real VPT or STEVE-1
network (vendored MIT code, torch imported lazily); tests use
:class:`rsg.policy_vpt.testing.FakeVptModel`.

:class:`ModelSpec` says which checkpoint to run. It comes from ``models.policy_weights_path``:

* a VPT/STEVE-1 ``.weights`` file: the ``.model`` file is found beside it (same stem, or
  ``2x.model`` for the 2x RL checkpoints, ``vpt/2x.model`` for ``steve1.weights``);
* a ``.yaml``/``.json`` experiment file (``models/policy_vpt.yaml``) with ``kind``,
  ``weights``, ``model`` (relative to the file), ``device``, ``stochastic``, ``cond_scale``,
  ``prompt``, ``seed``, ``chunk_ticks``, ``chunk_camera``, ``aspect``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import numpy as np

from .vendor import MODELS_DIR

Kind = Literal["vpt", "steve1"]
SPEC_SUFFIXES = (".yaml", ".yml", ".json")
NATIVE_SUFFIXES = (".weights",) + SPEC_SUFFIXES


@dataclass(frozen=True)
class StepOut:
    factored: dict[str, np.ndarray]
    info: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class PolicyModel(Protocol):
    name: str

    def reset(self) -> None: ...

    def set_goal(self, embedding: np.ndarray | None) -> None: ...

    def step(self, img: np.ndarray, *, first: bool) -> StepOut: ...


@dataclass(frozen=True)
class ModelSpec:
    kind: Kind
    weights_file: Path
    model_file: Path
    device: str | None = None  # None: mps when available, else cpu
    stochastic: bool = True  # VPT samples (Gumbel); argmax play is a known failure mode
    cond_scale: float = 7.0  # STEVE-1 classifier-free guidance
    prompt: str | None = None  # STEVE-1 default goal (a visual prompt name or text)
    seed: int | None = None
    chunk_ticks: int = 1
    chunk_camera: Literal["first", "spread", "repeat"] = "first"
    aspect: Literal["squash", "crop_16_9"] = "squash"
    source: Path | None = None  # the file the spec was read from

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.weights_file.name}"

    def missing_files(self) -> list[Path]:
        return [p for p in (self.weights_file, self.model_file) if not p.is_file()]

    @staticmethod
    def is_native(path: Path | str | None) -> bool:
        return path is not None and Path(path).suffix.lower() in NATIVE_SUFFIXES

    @classmethod
    def from_path(cls, path: Path | str) -> "ModelSpec":
        p = Path(path)
        if p.suffix.lower() in SPEC_SUFFIXES:
            return cls._from_file(p)
        if p.suffix.lower() != ".weights":
            raise ValueError(f"{p} is neither a VPT/STEVE-1 .weights file nor an experiment spec ({', '.join(SPEC_SUFFIXES)})")
        kind: Kind = "steve1" if "steve1" in p.name.lower() else "vpt"
        return cls(kind=kind, weights_file=p, model_file=guess_model_file(p, kind), source=p)

    @classmethod
    def _from_file(cls, p: Path) -> "ModelSpec":
        text = p.read_text(encoding="utf-8")
        if p.suffix.lower() == ".json":
            raw = json.loads(text)
        else:
            import yaml  # noqa: PLC0415

            raw = yaml.safe_load(text)
        if not isinstance(raw, dict):
            raise ValueError(f"{p}: expected a mapping")
        allowed = {"kind", "weights", "model", "device", "stochastic", "cond_scale", "prompt", "seed", "chunk_ticks", "chunk_camera", "aspect"}
        unknown = set(raw) - allowed
        if unknown:
            raise ValueError(f"{p}: unknown keys {sorted(unknown)} (allowed: {sorted(allowed)})")
        base = p.parent
        weights = (base / str(raw["weights"])).resolve() if "weights" in raw else None
        if weights is None:
            raise ValueError(f"{p}: 'weights' is required")
        kind = raw.get("kind") or ("steve1" if "steve1" in weights.name.lower() else "vpt")
        if kind not in ("vpt", "steve1"):
            raise ValueError(f"{p}: kind must be vpt or steve1")
        model = (base / str(raw["model"])).resolve() if raw.get("model") else guess_model_file(weights, kind)
        spec = cls(kind=kind, weights_file=weights, model_file=model, source=p)
        upd: dict[str, Any] = {}
        for key in ("device", "prompt", "chunk_camera", "aspect"):
            if raw.get(key) is not None:
                upd[key] = str(raw[key])
        for key, typ in (("stochastic", bool), ("cond_scale", float), ("seed", int), ("chunk_ticks", int)):
            if raw.get(key) is not None:
                upd[key] = typ(raw[key])
        return replace(spec, **upd) if upd else spec


def guess_model_file(weights: Path, kind: Kind) -> Path:
    """The ``.model`` architecture file for a ``.weights`` checkpoint."""
    same = weights.with_suffix(".model")
    if same.is_file():
        return same
    name = weights.name.lower()
    vpt_dir = weights.parent if weights.parent.name == "vpt" else weights.parent.parent / "vpt"
    if kind == "steve1" or "2x" in name:
        return vpt_dir / "2x.model"
    if "3x" in name:
        return vpt_dir / "foundation-model-3x.model"
    if "1x" in name:
        return vpt_dir / "foundation-model-1x.model"
    return same


def default_spec(kind: Kind = "vpt", models_dir: Path = MODELS_DIR) -> ModelSpec:
    """The downloaded checkpoints: VPT ``rl-from-early-game-2x`` or STEVE-1."""
    if kind == "steve1":
        return ModelSpec(kind="steve1", weights_file=models_dir / "steve1" / "steve1.weights", model_file=models_dir / "vpt" / "2x.model", prompt="wood")
    return ModelSpec(kind="vpt", weights_file=models_dir / "vpt" / "rl-from-early-game-2x.weights", model_file=models_dir / "vpt" / "2x.model")


class TorchVptModel:
    """The real network (VPT or STEVE-1) on MPS or CPU. Build with :meth:`load`."""

    def __init__(self, spec: ModelSpec) -> None:
        self.spec = spec
        self.name = spec.label
        self.device: str | None = None
        self.report: Any = None
        self._policy: Any = None
        self._mapper: Any = None
        self._state: Any = None
        self._goal: Any = None
        self._torch: Any = None
        self._first = True

    def load(self) -> Any:
        import torch  # noqa: PLC0415

        from .loader import build_steve1, build_vpt, pick_device  # noqa: PLC0415

        device = pick_device(self.spec.device)
        if self.spec.seed is not None:
            torch.manual_seed(int(self.spec.seed))
        builder = build_steve1 if self.spec.kind == "steve1" else build_vpt
        policy, mapper, report = builder(self.spec.model_file, self.spec.weights_file, device)
        self._torch, self._policy, self._mapper, self.report, self.device = torch, policy, mapper, report, device
        self.reset()
        return report

    @property
    def loaded(self) -> bool:
        return self._policy is not None

    def reset(self) -> None:
        if self._policy is None:
            return
        self._state = self._policy.initial_state(2 if self.spec.kind == "steve1" else 1)
        self._first = True

    def set_goal(self, embedding: np.ndarray | None) -> None:
        if self.spec.kind != "steve1":
            self._goal = None
            return
        if embedding is None:
            self._goal = None
            return
        e = np.asarray(embedding, dtype=np.float32).reshape(1, -1)
        self._goal = self._torch.from_numpy(e).to(self.device)

    def step(self, img: np.ndarray, *, first: bool) -> StepOut:
        if self._policy is None:
            raise RuntimeError("TorchVptModel.load() has not run")
        torch = self._torch
        if img.shape != (128, 128, 3) or img.dtype != np.uint8:
            raise ValueError(f"expected a (128, 128, 3) uint8 frame, got {img.shape} {img.dtype}")
        t0 = time.perf_counter()
        with torch.no_grad():
            x = torch.from_numpy(np.ascontiguousarray(img)[None]).to(self.device)
            f = torch.tensor([bool(first or self._first)], device=self.device)
            if self.spec.kind == "steve1":
                if self._goal is None:
                    raise RuntimeError("STEVE-1 needs a goal embedding (set_goal) before step")
                pd, self._state = self._policy.guided_logits(x, self._goal, f, self._state, float(self.spec.cond_scale))
            else:
                obs = {"img": x.unsqueeze(1)}
                (pd, _v, _), self._state = self._policy(obs=obs, first=f.unsqueeze(1), state_in=self._state)
            ac = self._policy.pi_head.sample(pd, deterministic=not self.spec.stochastic)
            ac = {k: v[:, 0].cpu().numpy() for k, v in ac.items()}
        if self.device == "mps":
            torch.mps.synchronize()
        self._first = False
        factored = self._mapper.to_factored(ac)
        return StepOut(
            factored={"buttons": np.asarray(factored["buttons"]).reshape(-1), "camera": np.asarray(factored["camera"]).reshape(-1)},
            info={"model_ms": (time.perf_counter() - t0) * 1000.0, "joint": {k: int(np.asarray(v).reshape(-1)[0]) for k, v in ac.items()}},
        )
