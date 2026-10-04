"""Aim math: frame pixels -> view angles -> mouse counts, and the per-machine aim gain.

Pixels to angles
    The 1.16.1 client renders a symmetric perspective whose FOV option is the VERTICAL field
    of view; the crosshair is the exact viewport centre. :func:`screen_aim_deltas` uses
    :class:`~rsg.perception.detector.camera.CameraModel` (the same model the detector uses)
    to turn a frame pixel into the yaw / pitch change that puts it under the crosshair,
    given the FOV in force and the current camera pitch (exact for yaw; when the pitch is
    unknown a level camera is assumed and the result says so). The new pitch is clamped
    to [-90, 90] as the client clamps it.

Angles to counts
    Mouse motion turns the camera by ``counts / gain`` degrees, with separate yaw and pitch
    gains (``counts_per_degree_*``). The gain depends on the sensitivity option, the OS
    delta units of injected events and the display, so it is CALIBRATED per machine and
    profile (:func:`calibrate_aim_gain`: send known counts, read the F3 facing, fit through
    the origin, check linearity) and stored by :class:`AimGainStore`. When no calibration
    exists, :func:`gain_from_facts` derives a provisional gain from the client's
    sensitivity curve IF the fact base carries it (``client.mouse.*``, a core change
    request; see docs/modules/body_pixel.md); otherwise aiming raises ``NotConfigured``.
    :class:`CountAccumulator` carries the fractional count left by rounding to the next
    move, so many small corrections do not drift.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.config import ClientSettingsProfile, Settings
from rsg.core.errors import FactNotFound, NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.units import Facing, wrap_degrees, yaw_delta
from rsg.perception.detector.camera import CameraModel

COMPONENT = "body_pixel.aim_gain"
CALIBRATE_HINT = "calibrate the aim gain on this machine: rsg selftest --calibrate-aim (needs a loaded world with F3 open)"

FACT_TURN_DEGREES = "client.mouse.turn_degrees_per_unit"
FACT_SENSITIVITY_CURVE = "client.mouse.sensitivity_curve"

PITCH_LIMIT = 90.0
"""F3 pitch range [-90, 90] (rsg.core.units)."""


class AimGain(BaseModel):
    """Mouse counts per degree of camera turn (positive counts turn right / look down)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    counts_per_degree_yaw: float = Field(gt=0)
    counts_per_degree_pitch: float = Field(gt=0)
    source: Literal["calibrated", "facts"]
    profile_key: str | None = None
    samples: int = 0
    residual_deg: float | None = None  # RMS fit residual of the calibration
    measured_at: str | None = None

    @property
    def provisional(self) -> bool:
        return self.source != "calibrated"

    def counts(self, dyaw_deg: float, dpitch_deg: float) -> tuple[float, float]:
        return dyaw_deg * self.counts_per_degree_yaw, dpitch_deg * self.counts_per_degree_pitch

    def degrees(self, dx: float, dy: float) -> tuple[float, float]:
        return dx / self.counts_per_degree_yaw, dy / self.counts_per_degree_pitch


class AimGainStore:
    """JSON gains under ``<calibration_dir>/<machine_id>/pixel/aim_gain_<profile key>.json``."""

    def __init__(self, root: Path | str, machine_id: str) -> None:
        self.root = Path(root).expanduser()
        self.machine_id = machine_id

    @classmethod
    def from_settings(cls, settings: Settings, machine_id: str) -> "AimGainStore":
        return cls(settings.paths.calibration_dir, machine_id)

    def path_for(self, profile: ClientSettingsProfile) -> Path:
        return self.root / self.machine_id / "pixel" / f"aim_gain_{profile.calibration_key()}.json"

    def load(self, profile: ClientSettingsProfile) -> AimGain | None:
        p = self.path_for(profile)
        if not p.is_file():
            return None
        gain = AimGain.model_validate(json.loads(p.read_text(encoding="utf-8")))
        if gain.profile_key is not None and gain.profile_key != profile.calibration_key():
            return None
        return gain

    def save(self, gain: AimGain, profile: ClientSettingsProfile) -> Path:
        p = self.path_for(profile)
        p.parent.mkdir(parents=True, exist_ok=True)
        g = gain if gain.profile_key else gain.model_copy(update={"profile_key": profile.calibration_key()})
        p.write_text(json.dumps(g.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
        return p


def gain_from_facts(facts: FactBase | None, sensitivity: float | None) -> AimGain | None:
    """Provisional gain from the client's sensitivity curve, when the fact base carries it.

    ``client.mouse.sensitivity_curve`` = ``{scale, offset, power, multiplier}``: the per-count
    rotation unit is ``(sensitivity * scale + offset) ** power * multiplier`` and one unit turns
    ``client.mouse.turn_degrees_per_unit`` degrees. None when either fact or the sensitivity is missing.
    """
    if facts is None or sensitivity is None:
        return None
    try:
        turn = facts.num(FACT_TURN_DEGREES)
        curve = facts.value(FACT_SENSITIVITY_CURVE).value
    except (FactNotFound, TypeError):
        return None
    if not isinstance(curve, dict):
        return None
    try:
        f = float(sensitivity) * float(curve["scale"]) + float(curve["offset"])
        unit = f ** float(curve["power"]) * float(curve["multiplier"])
    except (KeyError, TypeError, ValueError):
        return None
    deg_per_count = unit * turn
    if not deg_per_count > 0:
        return None
    g = 1.0 / deg_per_count
    return AimGain(counts_per_degree_yaw=g, counts_per_degree_pitch=g, source="facts")


# ------------------------------------------------------------------------------------------------------------
# angles


@dataclass(frozen=True)
class AimDeltas:
    dyaw_deg: float
    dpitch_deg: float
    target_pitch: float | None  # absolute pitch after the turn (None when the pitch is unknown)
    assumed_level: bool  # the current pitch was unknown; a level camera was assumed
    clamped: bool  # the target pitch hit the [-90, 90] limit


def clamp_pitch(p: float) -> float:
    return max(-PITCH_LIMIT, min(PITCH_LIMIT, p))


def screen_aim_deltas(px: float, py: float, frame_size: tuple[int, int], vfov_deg: float, pitch: float | None) -> AimDeltas:
    """Yaw / pitch change that brings frame pixel (px, py) under the crosshair."""
    w, h = frame_size
    cam = CameraModel(int(w), int(h), float(vfov_deg))
    off = cam.pixel_to_offsets(px, py, pitch=pitch if pitch is not None else 0.0)
    dpitch = off.pitch_offset_deg
    target = None
    clamped = False
    if pitch is not None:
        raw = pitch + dpitch
        target = clamp_pitch(raw)
        clamped = target != raw
        dpitch = target - pitch
    return AimDeltas(off.yaw_offset_deg, dpitch, target, pitch is None, clamped)


def look_deltas(current: Facing, yaw: float, pitch: float) -> AimDeltas:
    """Shortest turn from ``current`` to the absolute facing (yaw, pitch)."""
    target = clamp_pitch(pitch)
    return AimDeltas(yaw_delta(current.yaw, wrap_degrees(yaw)), target - current.pitch, target, False, target != pitch)


class CountAccumulator:
    """Rounds fractional counts, carrying the remainder to the next move."""

    def __init__(self) -> None:
        self.rx = 0.0
        self.ry = 0.0

    def take(self, fx: float, fy: float) -> tuple[int, int]:
        tx, ty = fx + self.rx, fy + self.ry
        ix, iy = int(round(tx)), int(round(ty))
        self.rx, self.ry = tx - ix, ty - iy
        return ix, iy

    def reset(self) -> None:
        self.rx = self.ry = 0.0


# ------------------------------------------------------------------------------------------------------------
# calibration


@dataclass(frozen=True)
class AimSample:
    """Counts sent on one axis and the measured F3 angle change."""

    axis: Literal["yaw", "pitch"]
    counts: int
    degrees: float


class AimCalibrationError(RuntimeError):
    """The calibration could not produce a trustworthy gain (unreadable F3, non-linear response)."""


def fit_axis(samples: Sequence[AimSample]) -> tuple[float, float]:
    """Least-squares gain through the origin (counts = g * degrees) and the RMS residual in degrees."""
    num = sum(s.counts * s.degrees for s in samples)
    den = sum(s.degrees * s.degrees for s in samples)
    if den <= 0 or num <= 0:
        raise AimCalibrationError("no measurable rotation (is the camera captured and F3 visible?)")
    g = num / den
    res = math.sqrt(sum((s.degrees - s.counts / g) ** 2 for s in samples) / len(samples))
    return g, res


def fit_gain(samples: Sequence[AimSample], *, max_residual_deg: float, profile_key: str | None = None) -> AimGain:
    yaw = [s for s in samples if s.axis == "yaw"]
    pitch = [s for s in samples if s.axis == "pitch"]
    if len(yaw) < 2 or len(pitch) < 2:
        raise AimCalibrationError("need at least two samples per axis")
    gy, ry = fit_axis(yaw)
    gp, rp = fit_axis(pitch)
    res = max(ry, rp)
    if res > max_residual_deg:
        raise AimCalibrationError(f"rotation is not linear in counts (residual {res:.3f} deg > {max_residual_deg}); disable mouse acceleration / raw input issues")
    return AimGain(
        counts_per_degree_yaw=gy,
        counts_per_degree_pitch=gp,
        source="calibrated",
        profile_key=profile_key,
        samples=len(samples),
        residual_deg=res,
        measured_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


async def calibrate_aim_gain(
    turn: Callable[[int, int], Awaitable[object]],
    read_facing: Callable[[], Awaitable[Facing | None]],
    *,
    yaw_counts: Sequence[int] = (300, 600, -900),
    pitch_counts: Sequence[int] = (150, -300, 150),
    max_residual_deg: float = 0.3,
    profile_key: str | None = None,
) -> AimGain:
    """Send known counts, read the F3 facing after each move, and fit both gains.

    ``turn(dx, dy)`` injects relative counts (the camera must be captured, in game, world
    running); ``read_facing()`` returns the F3 facing of a fresh frame. The pitch sequence is
    mirrored when the camera looks down so that it never reaches the +-90 clamp.
    """
    samples: list[AimSample] = []
    start = await read_facing()
    if start is None:
        raise AimCalibrationError("F3 facing unreadable before calibration")
    prev = start
    for c in yaw_counts:
        await turn(int(c), 0)
        now = await read_facing()
        if now is None:
            raise AimCalibrationError("F3 facing unreadable during the yaw sweep")
        samples.append(AimSample("yaw", int(c), yaw_delta(prev.yaw, now.yaw)))
        prev = now
    sign = -1 if prev.pitch > 0 else 1
    for c in pitch_counts:
        cc = int(c) * sign
        await turn(0, cc)
        now = await read_facing()
        if now is None:
            raise AimCalibrationError("F3 facing unreadable during the pitch sweep")
        if abs(now.pitch) >= PITCH_LIMIT - 1e-6:
            raise AimCalibrationError("pitch reached the clamp during calibration; level the camera and retry")
        samples.append(AimSample("pitch", cc, now.pitch - prev.pitch))
        prev = now
    # flip signs so every sample has positive counts for the through-origin fit
    norm = [AimSample(s.axis, abs(s.counts), s.degrees if s.counts > 0 else -s.degrees) for s in samples]
    return fit_gain(norm, max_residual_deg=max_residual_deg, profile_key=profile_key)


def require_gain(gain: AimGain | None) -> AimGain:
    if gain is None:
        raise NotConfigured(COMPONENT, CALIBRATE_HINT, doc="docs/modules/body_pixel.md")
    return gain


__all__ = [
    "AimCalibrationError",
    "AimDeltas",
    "AimGain",
    "AimGainStore",
    "AimSample",
    "CountAccumulator",
    "FACT_SENSITIVITY_CURVE",
    "FACT_TURN_DEGREES",
    "calibrate_aim_gain",
    "clamp_pitch",
    "fit_axis",
    "fit_gain",
    "gain_from_facts",
    "look_deltas",
    "require_gain",
    "screen_aim_deltas",
]
