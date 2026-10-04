"""Optional AUDIO channel: loopback capture of the game's sound -> :class:`AudioCue` readings.

Subtitles remain the primary sound channel (they name the sound and show its side). Audio is
a human-analogous extra, off by default; it needs ``audio.enabled: true`` and
``audio.device`` (a loopback device such as BlackHole on macOS) and the ``sounddevice``
package, none of which exist here, so :class:`LoopbackAudioSource` is a placeholder that
reports UNAVAILABLE until they do.

The signal processing is pure numpy and tested on synthetic signals:

* :class:`OnsetDetector` keeps a per-channel noise floor and reports an onset when a block's
  energy exceeds ``onset_ratio`` times the floor (and an absolute minimum).
* :func:`stereo_direction_deg` turns the inter-channel level difference into a bearing in
  [-90, 90] degrees, positive to the RIGHT (the Detection yaw-offset convention). Stereo
  panning cannot tell front from back, so a bearing is a side, not a direction; ``None`` when
  the signal is too weak or mono.
* :class:`TemplateClassifier` names a cue only when its log-spectrum matches a template the
  operator recorded on this machine (``<calibration_dir>/<machine>/audio_templates/*.npz``)
  above a cosine-similarity threshold. Unnamed onsets carry the key ``"onset"``: something
  made a sound on that side; the cue never claims a sound event it did not match.
"""

from __future__ import annotations

import asyncio
import importlib.util
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable

import numpy as np

from rsg.core.availability import Availability, HealthReport, placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.observation import AudioCue, Frame, ObsChannel, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp

COMPONENT = "shell.audio"
UNCLASSIFIED_KEY = "onset"
ENABLE = "set audio.enabled: true and audio.device (a loopback device, e.g. BlackHole), and pip install sounddevice"


@dataclass(frozen=True)
class AudioTuning:
    sample_rate: int = 48_000
    block_s: float = 0.05
    onset_ratio: float = 4.0  # block energy / noise floor
    min_rms: float = 1e-3  # absolute floor (full scale = 1.0)
    floor_alpha: float = 0.05  # noise-floor smoothing (blocks without an onset)
    direction_min_rms: float = 2e-3
    cue_ttl_s: float = 1.0  # cues older than this are not reported
    max_cues: int = 16
    match_threshold: float = 0.9  # template cosine similarity
    fft_bins: int = 64


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if x.size else 0.0


def stereo_direction_deg(left_rms: float, right_rms: float, *, min_rms: float = 2e-3) -> float | None:
    """Side bearing from the level difference: -90 (left) .. +90 (right); None when weak."""
    total = left_rms + right_rms
    if total < min_rms:
        return None
    pan = (right_rms - left_rms) / total
    return math.degrees(math.asin(max(-1.0, min(1.0, pan))))


def log_spectrum(block: np.ndarray, bins: int) -> np.ndarray:
    """Mono log-magnitude spectrum pooled into ``bins`` bands (unit-normalised)."""
    mono = block.mean(axis=1) if block.ndim == 2 else block
    if mono.size == 0:
        return np.zeros(bins, dtype=np.float32)
    window = np.hanning(mono.size)
    mag = np.abs(np.fft.rfft(mono * window))
    bands = np.array_split(mag, bins)
    spec = np.log1p(np.array([b.mean() if b.size else 0.0 for b in bands], dtype=np.float64))
    n = np.linalg.norm(spec)
    return (spec / n).astype(np.float32) if n > 0 else spec.astype(np.float32)


@runtime_checkable
class CueClassifier(Protocol):
    def classify(self, block: np.ndarray) -> tuple[str, float] | None: ...


class TemplateClassifier:
    """Cosine match of a block's log-spectrum against recorded templates (key -> spectrum)."""

    def __init__(self, templates: Mapping[str, np.ndarray], *, threshold: float = 0.9, bins: int = 64) -> None:
        self.bins = bins
        self.threshold = threshold
        self.templates: dict[str, np.ndarray] = {}
        for key, spec in templates.items():
            v = np.asarray(spec, dtype=np.float32).ravel()
            if v.size != bins:
                raise ValueError(f"template {key!r} has {v.size} bins, expected {bins}")
            n = float(np.linalg.norm(v))
            if n == 0:
                raise ValueError(f"template {key!r} is all zeros")
            self.templates[key] = v / n

    @classmethod
    def load_dir(cls, directory: Path, *, threshold: float = 0.9, bins: int = 64) -> "TemplateClassifier":
        """Every ``<key>.npz`` (array ``spectrum``) in ``directory``."""
        templates: dict[str, np.ndarray] = {}
        for p in sorted(Path(directory).glob("*.npz")):
            with np.load(p) as z:
                templates[p.stem] = z["spectrum"]
        return cls(templates, threshold=threshold, bins=bins)

    @staticmethod
    def save(directory: Path, key: str, blocks: list[np.ndarray], *, bins: int = 64) -> Path:
        """Record a template from example blocks (operator tool)."""
        directory.mkdir(parents=True, exist_ok=True)
        spec = np.mean([log_spectrum(b, bins) for b in blocks], axis=0)
        path = directory / f"{key}.npz"
        np.savez(path, spectrum=spec)
        return path

    def classify(self, block: np.ndarray) -> tuple[str, float] | None:
        if not self.templates:
            return None
        s = log_spectrum(block, self.bins)
        best_key, best = None, -1.0
        for key, t in self.templates.items():
            sim = float(np.dot(s, t))
            if sim > best:
                best_key, best = key, sim
        if best_key is None or best < self.threshold:
            return None
        return best_key, best


@dataclass(frozen=True)
class TimedCue:
    cue: AudioCue
    wall: float
    confidence: float


class OnsetDetector:
    """Energy onsets over stereo blocks with a running per-block noise floor."""

    def __init__(self, tuning: AudioTuning | None = None, classifier: CueClassifier | None = None) -> None:
        self.tuning = tuning or AudioTuning()
        self.classifier = classifier
        self._floor: float | None = None

    @property
    def noise_floor(self) -> float | None:
        return self._floor

    def feed(self, block: np.ndarray, wall: float) -> TimedCue | None:
        """One block (samples x channels, float, full scale 1.0); returns a cue on an onset."""
        t = self.tuning
        b = np.asarray(block, dtype=np.float32)
        if b.ndim == 1:
            b = b[:, None]
        energy = rms(b)
        floor = self._floor
        if floor is None:
            self._floor = energy
            return None
        onset = energy >= t.min_rms and energy > t.onset_ratio * max(floor, 1e-9)
        if not onset:
            self._floor = (1 - t.floor_alpha) * floor + t.floor_alpha * energy
            return None
        direction = None
        if b.shape[1] >= 2:
            direction = stereo_direction_deg(rms(b[:, 0]), rms(b[:, 1]), min_rms=t.direction_min_rms)
        key, conf = UNCLASSIFIED_KEY, 0.5
        if self.classifier is not None:
            hit = self.classifier.classify(b)
            if hit is not None:
                key, conf = hit
        loud = 20.0 * math.log10(max(energy, 1e-9))
        return TimedCue(AudioCue(key=key, direction_deg=direction, loudness=loud), wall, conf)


class CueBuffer:
    """Thread-safe ring of recent cues (the capture callback writes, ``read`` drains by age)."""

    def __init__(self, ttl_s: float, max_cues: int) -> None:
        self.ttl_s = ttl_s
        self._cues: deque[TimedCue] = deque(maxlen=max_cues)
        self._lock = threading.Lock()

    def add(self, cue: TimedCue) -> None:
        with self._lock:
            self._cues.append(cue)

    def recent(self, now: float) -> list[TimedCue]:
        with self._lock:
            return [c for c in self._cues if now - c.wall <= self.ttl_s]


@placeholder(COMPONENT, ENABLE)
class LoopbackAudioSource:
    """AUDIO ObservationSource over a loopback capture device. UNAVAILABLE until enabled and opened."""

    channel = ObsChannel.AUDIO
    provenance = Provenance.AUDIO
    source_id = "shell.audio"

    def __init__(
        self,
        device: str | None,
        *,
        tuning: AudioTuning | None = None,
        classifier: CueClassifier | None = None,
        wall: Any = time.monotonic,
    ) -> None:
        self.device = device
        self.tuning = tuning or AudioTuning()
        self.detector = OnsetDetector(self.tuning, classifier)
        self.buffer = CueBuffer(self.tuning.cue_ttl_s, self.tuning.max_cues)
        self._wall = wall
        self._stream: Any = None
        self._error: str | None = None

    @property
    def running(self) -> bool:
        return self._stream is not None

    def feed(self, block: np.ndarray) -> None:
        """Push one captured block (also the device callback's path)."""
        cue = self.detector.feed(block, self._wall())
        if cue is not None:
            self.buffer.add(cue)

    @untested("needs sounddevice and a loopback device (audio.device)")
    def _open(self) -> None:
        if self.device is None:
            raise NotConfigured(COMPONENT, ENABLE, config_key="audio.device")
        import sounddevice as sd  # lazy: optional dependency

        frames = max(1, int(self.tuning.sample_rate * self.tuning.block_s))

        def callback(indata: np.ndarray, _frames: int, _time: Any, _status: Any) -> None:
            self.feed(indata.copy())

        stream = sd.InputStream(device=self.device, channels=2, samplerate=self.tuning.sample_rate, blocksize=frames, dtype="float32", callback=callback)
        stream.start()
        self._stream = stream

    async def start(self) -> None:
        if self._stream is None and self._error is None:
            try:
                await asyncio.to_thread(self._open)
            except NotConfigured:
                raise
            except Exception as exc:  # device missing / busy: report UNAVAILABLE on reads
                self._error = repr(exc)

    async def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        if self._stream is None:
            detail = self._error or "audio capture is not running (" + ENABLE + ")"
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail=detail)
        cues = self.buffer.recent(self._wall())
        conf = max((c.confidence for c in cues), default=0.5)
        return Reading.ok(tuple(c.cue for c in cues), provenance=self.provenance, stamp=stamp, source=self.source_id, confidence=conf)


def audio_templates_dir(settings: Settings, machine_id: str) -> Path:
    return Path(settings.paths.calibration_dir) / machine_id / "audio_templates"


def audio_source_from_settings(settings: Settings, *, machine_id: str | None = None) -> LoopbackAudioSource:
    """The AUDIO source the hybrid body (M08) and the PixelBody load. NotConfigured until enabled."""
    if not settings.audio.enabled:
        raise NotConfigured(COMPONENT, ENABLE, config_key="audio.enabled", env_var="RSG__AUDIO__ENABLED", doc="docs/ENABLING.md#audio")
    if not settings.audio.device:
        raise NotConfigured(COMPONENT, ENABLE, config_key="audio.device", env_var="RSG__AUDIO__DEVICE", doc="docs/ENABLING.md#audio")
    if importlib.util.find_spec("sounddevice") is None:
        raise NotConfigured(COMPONENT, "pip install sounddevice (loopback capture)", doc="docs/ENABLING.md#audio")
    classifier = None
    if machine_id is not None:
        d = audio_templates_dir(settings, machine_id)
        if d.is_dir():
            classifier = TemplateClassifier.load_dir(d)
    return LoopbackAudioSource(settings.audio.device, classifier=classifier)


def audio_availability(settings: Settings) -> HealthReport:
    try:
        audio_source_from_settings(settings)
    except NotConfigured as exc:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=str(exc), enable_hint=exc.what_to_set)
    return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail="configured; the device opens on body start (never run here)")


__all__ = [
    "AudioTuning",
    "CueBuffer",
    "CueClassifier",
    "LoopbackAudioSource",
    "OnsetDetector",
    "TemplateClassifier",
    "TimedCue",
    "UNCLASSIFIED_KEY",
    "audio_availability",
    "audio_source_from_settings",
    "audio_templates_dir",
    "log_spectrum",
    "rms",
    "stereo_direction_deg",
]
