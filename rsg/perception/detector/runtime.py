"""Learned detector runtime: the ``Detector`` protocol and the ONNX / TorchScript integrations.

No trained weights exist yet (they come from M21's teacher-projected labels), so the two
runtimes are in-place integrations that fail closed:

* :class:`OnnxDetector` / :class:`TorchDetector` raise ``NotConfigured`` until
  ``models.detector_weights_path`` and ``models.detector_class_map_path`` are set, and
  again (naming the package to install) when onnxruntime / torch is not importable. The
  heavy imports happen inside methods; the inference calls are ``@untested``.
* The pre- and post-processing around the model call is plain numpy and fully tested
  offline: :func:`letterbox`, :func:`decode_yolo_v8`, :func:`decode_xyxy` and
  :func:`unletterbox_boxes`.

``build_detector(settings)`` picks the runtime from ``models.detector_runtime``;
``detector_health(settings)`` reports the enablement state for ``rsg doctor``.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import cv2
import numpy as np

from rsg.core.availability import Availability, HealthReport, placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.observation import Frame

from .class_map import ClassMap, OutputFormat
from .postprocess import RawDetection

COMPONENT = "perception.detector"
ENABLE_HINT = (
    "set models.detector_weights_path and models.detector_class_map_path (RSG__MODELS__DETECTOR_WEIGHTS_PATH, "
    "RSG__MODELS__DETECTOR_CLASS_MAP_PATH) and install onnxruntime or torch (pip install -e '.[ml]')"
)


@runtime_checkable
class Detector(Protocol):
    """A learned object detector over full frames."""

    name: str
    class_map: ClassMap

    def health(self) -> HealthReport: ...

    def detect(self, frame: Frame) -> list[RawDetection]:
        """Boxes in FRAME pixels (letterbox undone), unfiltered by score (post-processing filters)."""
        ...


# --- pre / post processing (tested offline) -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Letterbox:
    scale: float
    pad_x: float
    pad_y: float
    input_size: tuple[int, int]  # (w, h)


def letterbox(bgr: np.ndarray, input_size: tuple[int, int], *, rgb: bool = True, pad_value: int = 114) -> tuple[np.ndarray, Letterbox]:
    """Resize preserving aspect into ``input_size`` (w, h), pad, -> float32 NCHW in [0, 1]."""
    iw, ih = input_size
    h, w = bgr.shape[:2]
    s = min(iw / w, ih / h)
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR if s > 1 else cv2.INTER_AREA)
    canvas = np.full((ih, iw, 3), pad_value, dtype=np.uint8)
    px, py = (iw - nw) // 2, (ih - nh) // 2
    canvas[py : py + nh, px : px + nw] = resized
    if rgb:
        canvas = canvas[:, :, ::-1]
    tensor = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None].astype(np.float32) / 255.0)
    return tensor, Letterbox(scale=s, pad_x=float(px), pad_y=float(py), input_size=input_size)


def unletterbox_boxes(xyxy: np.ndarray, lb: Letterbox) -> np.ndarray:
    """Model-input boxes -> frame-pixel boxes."""
    out = xyxy.astype(np.float64).copy()
    out[:, [0, 2]] = (out[:, [0, 2]] - lb.pad_x) / lb.scale
    out[:, [1, 3]] = (out[:, [1, 3]] - lb.pad_y) / lb.scale
    return out


def decode_yolo_v8(output: np.ndarray, num_classes: int, lb: Letterbox, min_score: float = 0.0) -> list[RawDetection]:
    """Decode a (1, 4 + nc, N) or (4 + nc, N) YOLOv8-style head: cx, cy, w, h, class scores."""
    arr = np.asarray(output)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2 or arr.shape[0] != 4 + num_classes:
        if arr.ndim == 2 and arr.shape[1] == 4 + num_classes:
            arr = arr.T
        else:
            raise ValueError(f"expected (4 + {num_classes}, N) output, got {tuple(np.asarray(output).shape)}")
    if arr.shape[1] == 0:
        return []
    cx, cy, bw, bh = arr[0], arr[1], arr[2], arr[3]
    scores = arr[4:]
    cls = scores.argmax(axis=0)
    best = scores[cls, np.arange(scores.shape[1])]
    sel = best >= min_score
    if not sel.any():
        return []
    xyxy = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)[sel]
    boxes = unletterbox_boxes(xyxy, lb)
    return [
        RawDetection(bbox=(float(b[0]), float(b[1]), float(b[2]), float(b[3])), score=float(s), class_index=int(c))
        for b, s, c in zip(boxes, best[sel], cls[sel])
    ]


def decode_xyxy(output: np.ndarray, lb: Letterbox, min_score: float = 0.0) -> list[RawDetection]:
    """Decode an (N, 6) or (1, N, 6) head: x0, y0, x1, y1, score, class index."""
    arr = np.asarray(output)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2 or arr.shape[1] != 6:
        raise ValueError(f"expected (N, 6) output, got {tuple(np.asarray(output).shape)}")
    arr = arr[arr[:, 4] >= min_score]
    if arr.shape[0] == 0:
        return []
    boxes = unletterbox_boxes(arr[:, :4], lb)
    return [
        RawDetection(bbox=(float(b[0]), float(b[1]), float(b[2]), float(b[3])), score=float(r[4]), class_index=int(r[5]))
        for b, r in zip(boxes, arr)
    ]


def decode_output(output: np.ndarray, class_map: ClassMap, lb: Letterbox) -> list[RawDetection]:
    floor = min([class_map.score_threshold, *[c.min_score for c in class_map.classes if c.min_score is not None]])
    if class_map.output_format is OutputFormat.YOLO_V8:
        return decode_yolo_v8(output, class_map.num_classes, lb, floor)
    return decode_xyxy(output, lb, floor)


# --- configuration --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DetectorPaths:
    weights: Path
    class_map: Path


def require_detector_paths(settings: Settings) -> DetectorPaths:
    """The configured weight and class-map paths, or NotConfigured naming what to set."""
    weights = settings.require("models.detector_weights_path", component=COMPONENT, what="set models.detector_weights_path to trained detector weights")
    cmap = settings.require("models.detector_class_map_path", component=COMPONENT, what="set models.detector_class_map_path to the detector class map (YAML/JSON)")
    return DetectorPaths(weights=Path(weights), class_map=Path(cmap))


def load_class_map(paths: DetectorPaths) -> ClassMap:
    """The configured class map, or NotConfigured when it is unreadable, malformed or for another version."""
    try:
        return ClassMap.load(paths.class_map)
    except NotConfigured:
        raise
    except Exception as exc:  # pydantic ValidationError, OSError, yaml / json errors
        raise NotConfigured(COMPONENT, f"class map invalid: {exc}", config_key="models.detector_class_map_path") from exc


def _module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def detector_health(settings: Settings) -> HealthReport:
    """Enablement state of the learned detector (never loads the model)."""
    try:
        paths = require_detector_paths(settings)
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=ENABLE_HINT)
    try:
        ClassMap.load(paths.class_map)
    except Exception as exc:  # malformed class map: configured but unusable
        return HealthReport(component=COMPONENT, availability=Availability.UNAVAILABLE, detail=f"class map invalid: {exc}", enable_hint=ENABLE_HINT)
    pkg = "onnxruntime" if settings.models.detector_runtime == "onnx" else "torch"
    if not _module_available(pkg):
        return HealthReport(
            component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=f"{pkg} is not installed", enable_hint=ENABLE_HINT
        )
    return HealthReport(
        component=COMPONENT,
        availability=Availability.UNTESTED,
        detail=f"{settings.models.detector_runtime} runtime configured with {paths.weights.name}; never exercised in this environment",
        enable_hint=ENABLE_HINT,
    )


# --- runtimes ---------------------------------------------------------------------------------------------


@placeholder(COMPONENT + ".onnx", ENABLE_HINT)
class OnnxDetector:
    """onnxruntime inference (CPU / CoreML providers). Fails closed until configured."""

    name = "onnx"

    def __init__(self, settings: Settings, *, providers: tuple[str, ...] = ("CoreMLExecutionProvider", "CPUExecutionProvider")) -> None:
        self.paths = require_detector_paths(settings)
        self.class_map = load_class_map(self.paths)
        if not _module_available("onnxruntime"):
            raise NotConfigured(COMPONENT, "install onnxruntime (pip install onnxruntime) to run the ONNX detector", config_key="models.detector_runtime")
        self._providers = providers
        self._session: Any = None

    def health(self) -> HealthReport:
        state = "loaded" if self._session is not None else "not loaded yet"
        return HealthReport(component=COMPONENT + ".onnx", availability=Availability.UNTESTED, detail=f"onnx session {state}", enable_hint=ENABLE_HINT)

    @untested("onnxruntime and trained weights are not available in this environment")
    def _load(self) -> Any:
        if self._session is None:
            try:
                import onnxruntime as ort  # heavy, optional
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise NotConfigured(COMPONENT, "install onnxruntime (pip install onnxruntime)") from exc
            available = set(ort.get_available_providers())
            providers = [p for p in self._providers if p in available] or ["CPUExecutionProvider"]
            try:
                self._session = ort.InferenceSession(str(self.paths.weights), providers=providers)
            except Exception as exc:  # a bad weights file will not get better by retrying
                raise NotConfigured(COMPONENT, f"could not load detector weights: {exc}", config_key="models.detector_weights_path") from exc
        return self._session

    @untested("onnxruntime and trained weights are not available in this environment")
    def detect(self, frame: Frame) -> list[RawDetection]:
        sess = self._load()
        tensor, lb = letterbox(frame.pixels, self.class_map.input_size, rgb=self.class_map.input_rgb)
        inp = sess.get_inputs()[0].name
        outputs = sess.run(None, {inp: tensor})
        return decode_output(outputs[0], self.class_map, lb)


@placeholder(COMPONENT + ".torch", ENABLE_HINT)
class TorchDetector:
    """TorchScript inference (``torch.jit.load``; MPS when available). Fails closed until configured."""

    name = "torch"

    def __init__(self, settings: Settings) -> None:
        self.paths = require_detector_paths(settings)
        self.class_map = load_class_map(self.paths)
        if not _module_available("torch"):
            raise NotConfigured(COMPONENT, "install torch (pip install torch) to run the TorchScript detector", config_key="models.detector_runtime")
        self._model: Any = None
        self._device: Any = None

    def health(self) -> HealthReport:
        state = "loaded" if self._model is not None else "not loaded yet"
        return HealthReport(component=COMPONENT + ".torch", availability=Availability.UNTESTED, detail=f"torch model {state}", enable_hint=ENABLE_HINT)

    @untested("torch and trained weights are not available in this environment")
    def _load(self) -> Any:
        if self._model is None:
            try:
                import torch  # heavy, optional
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise NotConfigured(COMPONENT, "install torch (pip install torch)") from exc
            self._device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
            try:
                self._model = torch.jit.load(str(self.paths.weights), map_location=self._device).eval()
            except Exception as exc:  # a bad weights file will not get better by retrying
                raise NotConfigured(COMPONENT, f"could not load detector weights: {exc}", config_key="models.detector_weights_path") from exc
        return self._model

    @untested("torch and trained weights are not available in this environment")
    def detect(self, frame: Frame) -> list[RawDetection]:
        import torch  # heavy, optional

        model = self._load()
        tensor, lb = letterbox(frame.pixels, self.class_map.input_size, rgb=self.class_map.input_rgb)
        with torch.inference_mode():
            out = model(torch.from_numpy(tensor).to(self._device))
        if isinstance(out, (tuple, list)):
            out = out[0]
        return decode_output(out.detach().cpu().numpy(), self.class_map, lb)


def build_detector(settings: Settings) -> Detector:
    """The configured learned detector, or NotConfigured (callers degrade to classical CV)."""
    require_detector_paths(settings)
    if settings.models.detector_runtime == "torch":
        return TorchDetector(settings)
    return OnnxDetector(settings)
