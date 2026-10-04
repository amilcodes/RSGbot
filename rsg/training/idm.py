"""Inverse dynamics model (IDM): actions from video (Track B).

Recipe (design report, "Data: distil privileged teachers and label speedrun video"): record a
few hundred hours of input-logged 1.16.1 play (``EpisodeSource.HUMAN_INPUT_LOGGED``),
weighted toward the bastion, fortress, eye-measurement and End segments; train a
non-causal IDM that sees frames before AND after a tick and predicts the action taken at
that tick; then label speedrun video with it (``EpisodeSource.IDM_LABELLED``), keeping
each label's confidence so low-confidence ticks carry no target.

Offline and tested here:

* :class:`IdmWindow` and :func:`window_indices`: the non-causal frame window per tick,
  edge-clamped;
* :func:`training_examples`: weighted (episode, step) draws for IDM training, null actions
  optionally down-weighted (VPT drops most no-op ticks);
* :class:`IdmPrediction` -> :class:`IdmLabel` decoding with a calibrated confidence, and
  :class:`IdmVideoLabeler`, which runs ANY :class:`IdmModel` over a frame sequence and writes
  an IDM-labelled episode;
* :class:`VideoFrames`: frames from a local video file via OpenCV, resampled to the 20 Hz
  tick rate by timestamp (one IDM step is one tick; 30/60 fps video would otherwise give
  per-frame camera deltas a fraction of the per-tick size);
* metrics: :func:`keypress_accuracy`, :func:`camera_r2`.

Not runnable here (no torch, no weights): :class:`TorchIdmModel` (``@placeholder``) and
:func:`train_idm` (``@untested``), both NotConfigured without ``models.idm_weights_path`` /
torch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Protocol, Sequence, runtime_checkable

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.version import TICKS_PER_SECOND

from .actions import ActionSpace, PolicyAction
from .episodes import ActionSource, EpisodeReader, EpisodeSource, EpisodeWriter, SegmentWeights, step_weights
from .torch_models import build_idm_network, require_torch

COMPONENT = "training.idm"
ENABLE_HINT = "set models.idm_weights_path (RSG__MODELS__IDM_WEIGHTS_PATH) and install torch (pip install -e '.[ml]')"


class IdmWindow(BaseModel):
    """Frames before and after the labelled tick that the IDM sees (non-causal)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: int = Field(default=16, ge=0)
    after: int = Field(default=16, ge=0)

    @property
    def length(self) -> int:
        return self.before + 1 + self.after


def window_indices(n_frames: int, center: int, window: IdmWindow) -> np.ndarray:
    """Frame indices of the window around ``center``, clamped to [0, n_frames - 1] at the edges."""
    if n_frames <= 0:
        raise ValueError("no frames")
    if not 0 <= center < n_frames:
        raise IndexError(f"center {center} outside 0..{n_frames - 1}")
    idx = np.arange(center - window.before, center + window.after + 1)
    return np.clip(idx, 0, n_frames - 1)


def iter_windows(n_frames: int, window: IdmWindow, stride: int = 1) -> Iterator[tuple[int, np.ndarray]]:
    if stride < 1:
        raise ValueError("stride must be >= 1")
    for c in range(0, n_frames, stride):
        yield c, window_indices(n_frames, c, window)


class IdmExample(BaseModel):
    model_config = ConfigDict(frozen=True)

    episode_id: str
    step: int
    weight: float


def training_examples(
    readers: Sequence[EpisodeReader],
    weights: SegmentWeights,
    *,
    null_weight: float = 0.1,
    space: ActionSpace | None = None,
) -> list[IdmExample]:
    """Every labelled step of input-logged (or teacher) episodes with its sampling weight."""
    allowed = {EpisodeSource.HUMAN_INPUT_LOGGED, EpisodeSource.TEACHER_LOS, EpisodeSource.TEACHER_PRIVILEGED, EpisodeSource.SIM}
    out: list[IdmExample] = []
    for r in readers:
        if r.manifest.source not in allowed:
            continue  # IDM targets must be logged inputs, never IDM guesses or student actions
        w = step_weights(r, weights)
        for st in r.steps():
            if st.target is None or st.frame is None or w[st.index] <= 0:
                continue
            ww = float(w[st.index]) * (null_weight if st.target.is_null() else 1.0)
            if ww > 0:
                out.append(IdmExample(episode_id=r.episode_id, step=st.index, weight=ww))
    return out


class IdmPrediction(BaseModel):
    """Model output for one tick: per-button press probabilities and per-axis camera bin probabilities."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    button_probs: tuple[float, ...]
    camera_probs: tuple[tuple[float, ...], tuple[float, ...]]  # (yaw bins, pitch bins)


class IdmLabel(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    action: PolicyAction
    confidence: float = Field(ge=0.0, le=1.0)


def decode_prediction(pred: IdmPrediction, space: ActionSpace, index: int = 0) -> IdmLabel:
    """Threshold buttons at 0.5, argmax camera bins; confidence = the least certain factor."""
    bp = np.asarray(pred.button_probs, dtype=np.float64)
    if bp.shape != (space.n_buttons,):
        raise ValueError(f"expected {space.n_buttons} button probabilities, got {bp.shape}")
    if np.any((bp < 0) | (bp > 1)):
        raise ValueError("button probabilities must be in [0, 1]")
    cams = [np.asarray(c, dtype=np.float64) for c in pred.camera_probs]
    for c in cams:
        if c.shape != (space.camera.n_bins,) or np.any(c < 0) or abs(c.sum() - 1.0) > 1e-3:
            raise ValueError(f"camera probabilities must be a distribution over {space.camera.n_bins} bins")
    buttons = (bp >= 0.5).astype(np.uint8)
    cam_idx = np.asarray([int(np.argmax(c)) for c in cams])
    button_conf = float(np.min(np.maximum(bp, 1.0 - bp)))
    cam_conf = float(min(c.max() for c in cams))
    return IdmLabel(index=index, action=space.decode(buttons, cam_idx), confidence=min(button_conf, cam_conf))


@runtime_checkable
class IdmModel(Protocol):
    """Anything that maps a frame window (T x H x W x 3, BGR uint8) to an action prediction."""

    window: IdmWindow

    def predict(self, frames: np.ndarray) -> IdmPrediction: ...


class VideoFrames:
    """Frames from a local video file (OpenCV), resampled to ``target_fps`` and optionally resized to (w, h).

    Resampling uses each decoded frame's timestamp (``CAP_PROP_POS_MSEC``): for sample time
    ``k / target_fps`` the latest frame at or before it is emitted, so a 60 fps video gives
    every third frame and a 30 fps video alternates. A video slower than ``target_fps``
    cannot be upsampled and raises ``ValueError``. ``target_fps=None`` yields every frame
    (only for video already at the tick rate). Iteration yields ``(time_s, frame)``.
    """

    def __init__(self, path: Path | str, size: tuple[int, int] | None = None, *, target_fps: float | None = float(TICKS_PER_SECOND)) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(self.path)
        if target_fps is not None and target_fps <= 0:
            raise ValueError("target_fps must be positive")
        self.size = size
        self.target_fps = target_fps

    def source_fps(self) -> float | None:
        """The container's nominal frame rate (None when OpenCV cannot tell)."""
        cap = cv2.VideoCapture(str(self.path))
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS)) if cap.isOpened() else 0.0
        finally:
            cap.release()
        return fps if fps > 0 else None

    def _resize(self, frame: np.ndarray) -> np.ndarray:
        if self.size is not None and (frame.shape[1], frame.shape[0]) != self.size:
            return cv2.resize(frame, self.size, interpolation=cv2.INTER_AREA)
        return frame

    def __iter__(self) -> Iterator[tuple[float, np.ndarray]]:
        cap = cv2.VideoCapture(str(self.path))
        if not cap.isOpened():
            raise OSError(f"OpenCV cannot open {self.path}")
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        if self.target_fps is not None and fps > 0 and fps + 1e-6 < self.target_fps:
            cap.release()
            raise ValueError(f"{self.path} runs at {fps:g} fps, below the requested {self.target_fps:g} fps (cannot upsample)")
        period = 1.0 / self.target_fps if self.target_fps is not None else None
        eps = 1e-6
        next_t = 0.0
        prev: tuple[float, np.ndarray] | None = None
        index = 0
        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                t = float(cap.get(cv2.CAP_PROP_POS_MSEC)) / 1000.0
                if index > 0 and prev is not None and t <= prev[0] and fps > 0:
                    t = index / fps  # a container without usable timestamps
                index += 1
                if period is None:
                    yield t, self._resize(frame)
                    continue
                # every sample time before this frame takes the latest earlier frame
                while prev is not None and next_t < t - eps:
                    if prev[0] <= next_t + eps:
                        yield next_t, self._resize(prev[1])
                    next_t += period
                prev = (t, frame)
            if period is not None:
                while prev is not None and next_t <= prev[0] + eps:
                    yield next_t, self._resize(prev[1])
                    next_t += period
        finally:
            cap.release()

    def read_all(self, limit: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(frames T x H x W x 3, times_s T) at the target rate."""
        frames: list[np.ndarray] = []
        times: list[float] = []
        for t, f in self:
            frames.append(f)
            times.append(t)
            if limit is not None and len(frames) >= limit:
                break
        if not frames:
            raise ValueError(f"{self.path} has no readable frames")
        return np.stack(frames), np.asarray(times, dtype=np.float64)


class IdmVideoLabeler:
    """Labels a frame sequence with an IDM and writes an IDM-labelled episode.

    The frames must be at the tick rate (one frame per 20 Hz tick); :meth:`label_video`
    enforces it for a :class:`VideoFrames`. Recorded steps carry ``tick=None`` (a video has
    no game ticks) and the video timestamp as ``wall_s``.
    """

    def __init__(self, model: IdmModel, *, space: ActionSpace | None = None, min_confidence: float = 0.6) -> None:
        self.model = model
        self.space = space or ActionSpace()
        self.min_confidence = min_confidence

    def label(self, frames: np.ndarray, stride: int = 1) -> list[IdmLabel]:
        arr = np.asarray(frames)
        if arr.ndim != 4 or arr.shape[-1] != 3:
            raise ValueError("frames must be T x H x W x 3")
        out: list[IdmLabel] = []
        for c, idx in iter_windows(arr.shape[0], self.model.window, stride):
            out.append(decode_prediction(self.model.predict(arr[idx]), self.space, index=c))
        return out

    def label_video(self, video: VideoFrames, *, limit: int | None = None, stride: int = 1) -> tuple[np.ndarray, np.ndarray, list[IdmLabel]]:
        """Read a video at the tick rate and label it: (frames, times_s, labels)."""
        if video.target_fps is None or abs(video.target_fps - TICKS_PER_SECOND) > 1e-6:
            raise ValueError(f"IDM labelling needs frames resampled to the {TICKS_PER_SECOND} Hz tick rate (VideoFrames(target_fps={TICKS_PER_SECOND}))")
        frames, times = video.read_all(limit)
        return frames, times, self.label(frames, stride)

    def write_episode(self, frames: np.ndarray, labels: Sequence[IdmLabel], writer: EpisodeWriter, *, times_s: Sequence[float] | None = None) -> int:
        """One step per frame; ticks with confidence below the threshold get no target."""
        if writer.manifest.source is not EpisodeSource.IDM_LABELLED:
            raise ValueError("write IDM labels into an IDM_LABELLED episode")
        n = np.asarray(frames).shape[0]
        if times_s is not None and len(times_s) != n:
            raise ValueError("times_s must give one timestamp per frame")
        by_index = {lb.index: lb for lb in labels}
        kept = 0
        for i in range(n):
            lb = by_index.get(i)
            use = lb is not None and lb.confidence >= self.min_confidence
            writer.add_step(
                pixels=frames[i],
                tick=None,  # video has no game ticks; never invent them
                wall_s=float(times_s[i]) if times_s is not None else None,
                target=lb.action if use and lb is not None else None,
                target_by=ActionSource.IDM if use else ActionSource.NONE,
                target_confidence=lb.confidence if use and lb is not None else None,
            )
            kept += int(use)
        return kept


# --- metrics --------------------------------------------------------------------------------------------


def keypress_accuracy(pred: np.ndarray, true: np.ndarray) -> float:
    """Mean per-button accuracy over (N, n_buttons) binary arrays (VPT reports this figure)."""
    p, t = np.asarray(pred).astype(bool), np.asarray(true).astype(bool)
    if p.shape != t.shape or p.size == 0:
        raise ValueError("prediction and truth must be equal, non-empty shapes")
    return float(np.mean(p == t))


def camera_r2(pred_deg: np.ndarray, true_deg: np.ndarray) -> float:
    """Coefficient of determination of camera deltas, pooled over both axes."""
    p, t = np.asarray(pred_deg, dtype=np.float64).ravel(), np.asarray(true_deg, dtype=np.float64).ravel()
    if p.shape != t.shape or p.size < 2:
        raise ValueError("need matching camera arrays with at least two values")
    ss_res = float(np.sum((t - p) ** 2))
    ss_tot = float(np.sum((t - t.mean()) ** 2))
    if ss_tot == 0:
        return 1.0 if ss_res == 0 else float("-inf")
    return 1.0 - ss_res / ss_tot


# --- heavy parts (not runnable here) ------------------------------------------------------------------------


class IdmTrainConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window: IdmWindow = Field(default_factory=IdmWindow)
    input_size: tuple[int, int] = (128, 128)  # (w, h) after downscaling, as VPT's 128x128
    batch_size: int = Field(default=16, ge=1)
    lr: float = Field(default=3e-4, gt=0)
    epochs: int = Field(default=10, ge=1)
    null_weight: float = Field(default=0.1, ge=0.0)
    device: str = "cuda"
    out_path: Path | None = None


def _require_torch() -> Any:
    return require_torch(COMPONENT)


def idm_input(frames: np.ndarray, input_size: tuple[int, int]) -> np.ndarray:
    """Resize a T x H x W x 3 window to the IDM's (w, h) input, exactly as training does."""
    arr = np.asarray(frames)
    if arr.ndim != 4 or arr.shape[-1] != 3:
        raise ValueError("frames must be T x H x W x 3")
    w, h = input_size
    if arr.shape[1:3] == (h, w):
        return arr
    return np.stack([cv2.resize(f, (w, h), interpolation=cv2.INTER_AREA) for f in arr])


@placeholder(COMPONENT, ENABLE_HINT)
class TorchIdmModel:
    """TorchScript IDM loaded from ``models.idm_weights_path`` (implements :class:`IdmModel`)."""

    def __init__(
        self,
        settings: Settings,
        *,
        window: IdmWindow | None = None,
        device: str = "cpu",
        input_size: tuple[int, int] | None = None,
        config: "IdmTrainConfig | None" = None,
    ) -> None:
        weights = settings.models.idm_weights_path
        if weights is None or not Path(weights).exists():
            raise NotConfigured(
                COMPONENT, ENABLE_HINT, env_var="RSG__MODELS__IDM_WEIGHTS_PATH", config_key="models.idm_weights_path", doc="docs/ENABLING.md#vpt-policy"
            )
        self.weights = Path(weights)
        cfg = config or IdmTrainConfig()
        self.window = window or cfg.window
        self.input_size = input_size or cfg.input_size  # must equal the training resize
        self.device = device
        self._torch = _require_torch()
        self._module: Any = None

    @untested("needs torch and trained IDM weights")
    def _load(self) -> Any:
        if self._module is None:
            self._module = self._torch.jit.load(str(self.weights), map_location=self.device).eval()
        return self._module

    @untested("needs torch and trained IDM weights")
    def predict(self, frames: np.ndarray) -> IdmPrediction:
        torch = self._torch
        module = self._load()
        resized = idm_input(frames, self.input_size)
        x = torch.from_numpy(np.ascontiguousarray(resized[..., ::-1])).permute(0, 3, 1, 2).float().div(255.0).unsqueeze(0)
        with torch.no_grad():
            buttons_logits, yaw_logits, pitch_logits = module(x.to(self.device))
        bp = torch.sigmoid(buttons_logits[0]).cpu().numpy()
        yaw = torch.softmax(yaw_logits[0], dim=-1).cpu().numpy()
        pitch = torch.softmax(pitch_logits[0], dim=-1).cpu().numpy()
        return IdmPrediction(button_probs=tuple(float(v) for v in bp), camera_probs=(tuple(float(v) for v in yaw), tuple(float(v) for v in pitch)))


@untested("needs torch, a GPU and input-logged episodes")
def train_idm(examples: Sequence[IdmExample], readers: Sequence[EpisodeReader], config: IdmTrainConfig) -> Path:
    """Train the IDM on weighted input-logged steps; returns the TorchScript path.

    Raises ``NotConfigured`` without torch or without ``config.out_path``.
    """
    torch = _require_torch()
    if config.out_path is None:
        raise NotConfigured(COMPONENT, "set IdmTrainConfig.out_path for the trained model")
    if not examples:
        raise ValueError("no training examples")
    space = ActionSpace()
    by_id = {r.episode_id: r for r in readers}
    net = build_idm_network(space, config).to(config.device)
    opt = torch.optim.AdamW(net.parameters(), lr=config.lr)
    w = np.asarray([e.weight for e in examples], dtype=np.float64)
    rng = np.random.default_rng(0)
    steps_per_epoch = max(1, len(examples) // config.batch_size)
    for _epoch in range(config.epochs):
        for _ in range(steps_per_epoch):
            picks = rng.choice(len(examples), size=config.batch_size, p=w / w.sum())
            xs, bs, cs = [], [], []
            for i in picks:
                ex = examples[i]
                r = by_id[ex.episode_id]
                steps = r.steps()
                idx = window_indices(len(steps), ex.step, config.window)
                frames = idm_input(np.stack([r.frame(steps[j]) for j in idx]), config.input_size)
                target = steps[ex.step].target
                assert target is not None
                enc = space.encode(target)
                xs.append(frames)
                bs.append(enc.buttons)
                cs.append(enc.camera)
            x = torch.from_numpy(np.stack(xs)[..., ::-1].copy()).permute(0, 1, 4, 2, 3).float().div(255.0).to(config.device)
            b = torch.tensor(np.asarray(bs), dtype=torch.float32, device=config.device)
            c = torch.tensor(np.asarray(cs), dtype=torch.long, device=config.device)
            bl, yl, pl = net(x)
            loss = (
                torch.nn.functional.binary_cross_entropy_with_logits(bl, b)
                + torch.nn.functional.cross_entropy(yl, c[:, 0])
                + torch.nn.functional.cross_entropy(pl, c[:, 1])
            )
            opt.zero_grad()
            loss.backward()
            opt.step()
    scripted = torch.jit.script(net.cpu().eval())
    scripted.save(str(config.out_path))
    return config.out_path
