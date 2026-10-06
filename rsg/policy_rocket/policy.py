"""RocketPolicy: ROCKET-3 + SAM 2 behind the interface ``rsg.policy_vpt``'s skill wrapper drives.

:class:`rsg.policy_vpt.skills.LearnedTaskSkill` calls ``policy.reset(instruction)`` once and
``policy.decide(frame)`` per decision, and reads ``name``, ``needs_frames``, ``chunk`` and
``goal_source``. This class provides exactly that, plus the one thing VPT does not have:

* :meth:`RocketPolicy.set_target` -- once per instruction (and again when re-pointing): the
  spotter's pixel or box on a frame -> SAM 2 mask (whole frame) -> the same crop on image and
  mask -> 224x224 goal view -> ROCKET-3's goal tokens, cached (the goal cache).
* :meth:`RocketPolicy.decide` -- one step: frame -> 224x224 RGB (:mod:`.preprocess`) ->
  ROCKET-3 with the cached goal and its Transformer-XL memory -> the VPT factored action ->
  :func:`rsg.policy_vpt.decode.decode_factored` -> one tick's ``PolicyAction`` (the same
  decoder, camera bins and button order as VPT). ``info`` carries ROCKET-3's auxiliary
  outputs: ``target_visible`` (sigmoid of the visibility logit) and ``target_point``.
* :meth:`RocketPolicy.note_executed` -- the skill reports the action actually executed (after
  the safety filter); the next step feeds *that* back as ROCKET-3's previous-action token,
  as in training, not the action the model sampled.

All model calls (SAM 2 and ROCKET-3) run on one worker thread, so the event loop keeps serving
the body while MPS computes. torch is imported lazily; the model and segmenter are pluggable
(:class:`RocketModel`, :class:`Segmenter`; fakes in :mod:`rsg.policy_rocket.testing`).
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from rsg.core.availability import Availability, HealthReport
from rsg.core.errors import NotConfigured
from rsg.motor.policy.actions import PolicyAction
from rsg.policy_vpt.chunking import ChunkConfig
from rsg.policy_vpt.decode import VPT_BUTTONS, VPT_CAMERA, decode_factored, encode_factored
from rsg.policy_vpt.policy import Decision
from rsg.policy_vpt.preprocess import PreprocessConfig

from .controller import Interaction
from .preprocess import downscale_for_sam, frame_id_of, full_rgb, goal_view, pixels_and_meta, to_rocket_rgb, upscale_mask

COMPONENT = "motor.policy_rocket"
EXPERIMENT_NOTE = "experimental ROCKET-3 pointing controller (rsg.policy_rocket); research only, never validated in a live game"
FETCH_HINT = "python -m rsg.policy_rocket.fetch"


# -- pluggable parts ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class RocketStep:
    factored: dict[str, np.ndarray]  # VPT factored action: buttons (20,), camera (2,) [pitch_bin, yaw_bin]
    target_visible: float | None = None
    target_point: tuple[float, float] | None = None
    info: dict[str, Any] = field(default_factory=dict)


class RocketModel(Protocol):
    name: str

    def set_goal(self, goal_rgb: np.ndarray, goal_mask: np.ndarray, interaction: int, *, reset_memory: bool) -> None: ...

    def reset_memory(self) -> None: ...

    def step(self, img: np.ndarray, prev_env: dict[str, Any] | None) -> RocketStep: ...


class Segmenter(Protocol):
    def __call__(self, frame_rgb: np.ndarray, xy: tuple[float, float] | None = None, *, box: tuple[float, float, float, float] | None = None) -> tuple[np.ndarray, float]: ...


@dataclass(frozen=True)
class PointTarget:
    """Where the spotter pointed, in pixels of the frame it looked at."""

    xy: tuple[float, float] | None = None
    box: tuple[float, float, float, float] | None = None  # x0, y0, x1, y1

    def __post_init__(self) -> None:
        if self.xy is None and self.box is None:
            raise ValueError("a target needs a pixel or a box")
        if self.box is not None and not (self.box[0] < self.box[2] and self.box[1] < self.box[3]):
            raise ValueError(f"box must be (x0, y0, x1, y1) with x0 < x1 and y0 < y1, got {self.box}")

    def scaled(self, s: float) -> "PointTarget":
        return PointTarget(None if self.xy is None else (self.xy[0] * s, self.xy[1] * s), None if self.box is None else tuple(v * s for v in self.box))  # type: ignore[arg-type]

    def inside(self, w: int, h: int) -> bool:
        pts = [] if self.xy is None else [self.xy]
        if self.box is not None:
            pts += [(self.box[0], self.box[1]), (self.box[2] - 1e-6, self.box[3] - 1e-6)]
        return all(np.isfinite(x) and np.isfinite(y) and 0 <= x < w and 0 <= y < h for x, y in pts)


@dataclass(frozen=True)
class GoalInfo:
    frame_id: int | None
    interaction: str
    mask_score: float
    mask_frac: float  # fraction of the game image covered by the mask
    sam_ms: float
    encode_ms: float
    target: PointTarget
    point_in_mask: bool | None  # the spotter's pixel lies inside the mask (None for a box-only target)

    def as_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "interaction": self.interaction,
            "mask_score": round(self.mask_score, 3),
            "mask_frac": round(self.mask_frac, 4),
            "sam_ms": round(self.sam_ms, 1),
            "encode_ms": round(self.encode_ms, 1),
            "xy": None if self.target.xy is None else [round(v, 1) for v in self.target.xy],
            "box": None if self.target.box is None else [round(v, 1) for v in self.target.box],
            "point_in_mask": self.point_in_mask,
        }


# -- previous action in MineStudio's env layout ----------------------------------------------------------------------
def env_action(a: PolicyAction) -> dict[str, Any]:
    """A ``PolicyAction`` as the env action ROCKET-3's previous-action token embeds: 0/1 buttons
    keyed ``forward`` ... ``hotbar.N`` and ``camera`` = [pitch, yaw] degrees, snapped to VPT's
    camera bins (what the model saw in training)."""
    f = encode_factored(a)
    deg = VPT_CAMERA.decode(np.asarray(f["camera"]))
    out: dict[str, Any] = {name: int(v) for name, v in zip(VPT_BUTTONS, f["buttons"].tolist())}
    out["camera"] = [float(deg[0]), float(deg[1])]
    return out


NULL_ENV: dict[str, Any] = env_action(PolicyAction())


# -- the policy -----------------------------------------------------------------------------------------------------
class RocketPolicy:
    """A loaded ROCKET-3 (+ SAM 2) for the pointing skills; see the module docstring."""

    needs_frames = True
    task_skills_only = True  # rsg.motor.register(): no generic motor.policy_run for a goal-less ROCKET

    def __init__(
        self,
        *,
        model: RocketModel | None = None,
        segmenter: Segmenter | None = None,
        preprocess: PreprocessConfig | None = None,
        chunk: ChunkConfig | None = None,
        device: str | None = None,
        fp16: bool = False,
        deterministic: bool = False,
        sam_max_side: int = 1280,
        rocket_ckpt: Path | None = None,
        sam_ckpt: Path | None = None,
    ) -> None:
        self._model = model
        self._segmenter = segmenter
        self.preprocess = preprocess or PreprocessConfig()
        # 2 ticks per decision: ROCKET-3 steps take 70-83 ms on the M4 (models/bench_rocket_2026-10-06.json)
        self.chunk = chunk or ChunkConfig(ticks=2)
        self.device = device
        self.fp16 = bool(fp16)
        self.deterministic = bool(deterministic)
        self.sam_max_side = int(sam_max_side)
        self.rocket_ckpt = rocket_ckpt
        self.sam_ckpt = sam_ckpt
        self._executor: ThreadPoolExecutor | None = None
        self.goal: GoalInfo | None = None
        self.goal_source: str | None = None
        self._prev_env: dict[str, Any] | None = None
        self._first = True
        self.name = f"rocket3:{getattr(model, 'name', 'torch')}"

    # -- lifecycle -------------------------------------------------------------------------------------------------
    def _paths(self) -> tuple[Path, Path]:
        from .loader import ROCKET3_CKPT, SAM2_CKPT  # noqa: PLC0415

        return (self.rocket_ckpt or ROCKET3_CKPT), (self.sam_ckpt or SAM2_CKPT)

    @property
    def loaded(self) -> bool:
        return self._model is not None and self._segmenter is not None

    def availability(self) -> HealthReport:
        if not self.loaded:
            missing = [str(p) for p in self._paths() if not p.exists()]
            if missing:
                return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=f"missing {', '.join(missing)}", enable_hint=FETCH_HINT)
            return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail=f"weights present, not loaded; {EXPERIMENT_NOTE}")
        return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail=f"{self.name} loaded; {EXPERIMENT_NOTE}")

    def load(self) -> None:
        """Load ROCKET-3 and SAM 2 (torch, timm, sam2 needed; see docs/LICENSING.md)."""
        if self.loaded:
            return
        rocket_ckpt, sam_ckpt = self._paths()
        missing = [str(p) for p in (rocket_ckpt, sam_ckpt) if not p.exists()]
        if missing:
            raise NotConfigured(COMPONENT, f"missing {', '.join(missing)}: run {FETCH_HINT}", config_key="models.rocket3_path")
        try:
            import torch  # noqa: F401, PLC0415
            import timm  # noqa: F401, PLC0415
        except ImportError as exc:
            raise NotConfigured(COMPONENT, "install the rocket extras: pip install 'rsg-agent[rocket]' (and SAM 2 from github.com/facebookresearch/sam2)", doc="docs/LICENSING.md") from exc
        try:
            if self._model is None:
                self._model = TorchRocketModel(rocket_ckpt, device=self.device, fp16=self.fp16, deterministic=self.deterministic)
            if self._segmenter is None:
                self._segmenter = TorchSegmenter(sam_ckpt, device=self.device)
        except (RuntimeError, ValueError, OSError, KeyError, ImportError) as exc:
            raise NotConfigured(COMPONENT, f"ROCKET-3 / SAM 2 did not load: {type(exc).__name__}: {exc}"[:400], config_key="models.rocket3_path") from exc
        self.name = f"rocket3:{self._model.name}"

    def _require(self) -> tuple[RocketModel, Segmenter]:
        if self._model is None or self._segmenter is None:
            raise NotConfigured(COMPONENT, "RocketPolicy.load() has not run", config_key="models.rocket3_path")
        return self._model, self._segmenter

    async def _run(self, fn: Any, *args: Any, **kw: Any) -> Any:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rocket")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: fn(*args, **kw))

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None

    # -- the goal ------------------------------------------------------------------------------------------------------
    def _segment_sync(self, frame: Any, target: PointTarget) -> tuple[np.ndarray, float, float]:
        _, seg = self._require()
        t0 = time.perf_counter()
        rgb = full_rgb(frame, self.preprocess)
        small, s = downscale_for_sam(rgb, self.sam_max_side)
        t = target.scaled(s)
        mask, score = seg(small, t.xy, box=t.box)
        mask = upscale_mask(np.asarray(mask), rgb.shape[:2])
        return mask, float(score), (time.perf_counter() - t0) * 1000.0

    def _set_target_sync(self, frame: Any, target: PointTarget, interaction: Interaction, reset_memory: bool) -> tuple[GoalInfo, np.ndarray]:
        model, _ = self._require()
        px, _meta = pixels_and_meta(frame)
        h, w = px.shape[:2]
        if not target.inside(w, h):
            raise ValueError(f"target {target} outside the {w}x{h} frame")
        mask, score, sam_ms = self._segment_sync(frame, target)
        g_rgb, g_mask, frac = goal_view(frame, mask, self.preprocess)
        t0 = time.perf_counter()
        if frac > 0.0:
            model.set_goal(g_rgb, g_mask, int(interaction), reset_memory=reset_memory)
        enc_ms = (time.perf_counter() - t0) * 1000.0
        inside = None
        if target.xy is not None:
            x, y = int(target.xy[0]), int(target.xy[1])
            inside = bool(mask[min(max(y, 0), h - 1), min(max(x, 0), w - 1)])
        info = GoalInfo(frame_id_of(frame), interaction.name.lower(), score, frac, sam_ms, enc_ms, target, inside)
        return info, mask

    async def segment(self, frame: Any, target: PointTarget) -> tuple[np.ndarray, float]:
        """SAM 2 only: (whole-frame mask, score). Does not touch the goal."""
        mask, score, _ = await self._run(self._segment_sync, frame, target)
        return mask, score

    async def set_target(self, frame: Any, target: PointTarget, interaction: Interaction | str | int, *, reset_memory: bool = True) -> GoalInfo:
        """Segment ``target`` on ``frame`` and cache ROCKET-3's goal tokens (no goal is set when
        the mask is empty: the caller rejects the mask). ``reset_memory`` empties the
        Transformer-XL memory (a new instruction); the previous-action token restarts too."""
        it = interaction_of(interaction)
        info, _mask = await self._run(self._set_target_sync, frame, target, it, reset_memory)
        if info.mask_frac > 0.0:
            self.goal = info
            self.goal_source = f"sam2:{it.name.lower()}@{info.frame_id}"
            if reset_memory:
                self._prev_env = None
                self._first = True
        return info

    async def reset(self, instruction: str = "") -> None:
        """Start a run on the cached goal: empty memory, no previous action. ``instruction`` is
        ignored (ROCKET-3 takes no text; the goal is the mask)."""
        model, _ = self._require()
        if self.goal is None:
            raise NotConfigured(COMPONENT, "RocketPolicy.set_target() must run before reset(): ROCKET-3 is instructed by a mask, not text")
        await self._run(model.reset_memory)
        self._prev_env = None
        self._first = True

    def note_executed(self, action: PolicyAction | None) -> None:
        """The action executed on the last tick before the next decision (None: nothing ran)."""
        self._prev_env = NULL_ENV if action is None else env_action(action)

    # -- one step ------------------------------------------------------------------------------------------------------
    def _step_sync(self, frame: Any) -> Decision:
        model, _ = self._require()
        t0 = time.perf_counter()
        img = to_rocket_rgb(frame, self.preprocess)
        prev = None if self._first else (self._prev_env if self._prev_env is not None else NULL_ENV)
        out = model.step(img, prev)
        self._first = False
        action = decode_factored(out.factored)
        info = {"target_visible": out.target_visible, "target_point": out.target_point, **out.info}
        return Decision(action=action, factored=out.factored, infer_ms=(time.perf_counter() - t0) * 1000.0, info=info)

    async def decide(self, frame: Any) -> Decision:
        if frame is None:
            raise NotConfigured(COMPONENT, "ROCKET-3 needs frames; run it on a PixelBody")
        self._require()
        if self.goal is None:
            raise NotConfigured(COMPONENT, "no target: RocketPolicy.set_target() first")
        return await self._run(self._step_sync, frame)

    # -- skills --------------------------------------------------------------------------------------------------------
    def task_skills(self) -> list[Any]:
        """``policy_rocket.interact`` and ``policy_rocket.interact_protected``."""
        from .skills import build_rocket_skills  # noqa: PLC0415

        return build_rocket_skills(self)


def interaction_of(v: Interaction | str | int) -> Interaction:
    if isinstance(v, Interaction):
        return v
    if isinstance(v, str):
        return Interaction[v.upper()]
    return Interaction(int(v))


# -- torch implementations ------------------------------------------------------------------------------------------
class TorchRocketModel:
    """:class:`RocketModel` over :class:`rsg.policy_rocket.controller.RocketController`."""

    def __init__(self, ckpt: Path, *, device: str | None = None, fp16: bool = False, deterministic: bool = False) -> None:
        from .controller import RocketController  # noqa: PLC0415
        from .loader import build_rocket3  # noqa: PLC0415

        policy, rep = build_rocket3(ckpt, device=device)
        if rep.missing_keys or rep.unexpected_keys:
            raise ValueError(f"rocket3 checkpoint mismatch: missing {rep.missing_keys[:5]}, unexpected {rep.unexpected_keys[:5]}")
        if fp16:
            import torch  # noqa: PLC0415

            policy.set_vision_dtype(torch.float16)
        self.report = rep
        self.device = rep.device
        self.controller = RocketController(policy, rep.device, deterministic=deterministic)
        self.name = f"1.5x/{rep.device}/{'fp16-vision' if fp16 else 'fp32'}"

    def set_goal(self, goal_rgb: np.ndarray, goal_mask: np.ndarray, interaction: int, *, reset_memory: bool) -> None:
        self.controller.set_goal(goal_rgb, goal_mask, interaction, reset_memory=reset_memory)

    def reset_memory(self) -> None:
        self.controller.reset_memory()

    def step(self, img: np.ndarray, prev_env: dict[str, Any] | None) -> RocketStep:
        a = self.controller.act(img, prev_env=prev_env)
        factored = {k: np.asarray(v).reshape(-1) for k, v in a.factored.items()}
        return RocketStep(factored=factored, target_visible=a.target_visible, target_point=a.target_point, info={"model_ms": round(a.seconds * 1000.0, 1)})


class TorchSegmenter:
    """:class:`Segmenter` over SAM 2.1-tiny (:class:`rsg.policy_rocket.controller.PointToMask`)."""

    def __init__(self, ckpt: Path, *, device: str | None = None) -> None:
        from .controller import PointToMask  # noqa: PLC0415
        from .loader import build_sam2_predictor  # noqa: PLC0415

        predictor, rep = build_sam2_predictor(ckpt, device=device)
        self.report = rep
        self._p2m = PointToMask(predictor, rep.device)
        # the first SAM call after loading takes seconds (kernel warm-up): pay it at load time
        self._p2m(np.zeros((360, 640, 3), np.uint8), (320.0, 180.0))

    def __call__(self, frame_rgb: np.ndarray, xy: tuple[float, float] | None = None, *, box: tuple[float, float, float, float] | None = None) -> tuple[np.ndarray, float]:
        return self._p2m(frame_rgb, xy, box=box)
