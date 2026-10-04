"""Thrown eye-of-ender tracking: sprite + purple trail particles -> ``EyeThrow``.

A thrown eye is a small item sprite that flies about a dozen blocks toward the target
point, leaving purple particles every tick, rising when the target is far and sinking
when it is near; it then hovers briefly and either drops as an item (which falls and
stays visible, without particles) or shatters (vanishes in place). See the facts
``eye.sink_distance_blocks`` and ``eye.shatter_chance``; this tracker only reports what
it sees.

Per frame, :class:`EyeSpriteDetector` finds compact blobs matching the ``eye_sprite``
colour model (jar palette of the ``ender_eye`` texture, or the uncalibrated default),
opened morphologically so thin overlay lines (the F3 axis gizmo) cannot pass, and scores
each by ``purple_particles`` support in a window around it.

:class:`EyeThrowTracker` runs the state machine::

    idle --(sprite with particles)--> flight --(still for N frames)--> hover
    hover --(sprite without particles, moving down / resting)--> DROPPED
    hover --(vanishes in place)--> SHATTERED
    flight --(track lost)--> UNKNOWN

Behaviour (rising / sinking) is the sign of the least-squares slope of the sprite's
elevation over the second half of the flight (the first frames are dominated by the
launch offset below the camera). Elevation is the absolute ray elevation when the camera
facing is known, otherwise the elevation relative to the crosshair (valid because the
throw procedure keeps the camera still).

Ego-motion: the alignment procedure turns the camera while the eye hovers, and the agent
may turn to find an eye that left the view. When the camera model and facing are known,
every motion test runs in WORLD angles (``pixel_to_offsets(..., facing)``): "near" (the
same eye) is an angular jump below ``max_jump_frac`` of the vertical FOV, "still" is
below ``still_px`` pixel angles, and "fell" is an increase of the ray's depression by
``drop_px`` pixel angles. Without the facing the tests fall back to pixels (the throw
procedure keeps the camera still). A miss while the eye's last world direction projects
outside the current view is "out of view", not "vanished": it never ends a hover as
SHATTERED (after ``out_of_view_frames`` the throw ends as UNKNOWN).

While hovering, if the camera facing is known, ``aligned_facing`` is the absolute
direction of the ray through the sprite centre (so the alignment skill does not need a
pixel-perfect crosshair placement), and ``alignment_error_deg`` combines (in quadrature)
the centroid uncertainty, the FOV calibration error times the residual offset, the F3
facing display quantisation (``facing_quantum_deg``, uniform: ``q / sqrt(12)`` per axis)
and the facing change since the previous frame (a possibly lagging facing hint).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from rsg.core.observation import EyeBehaviour, EyeOutcome, EyeSample, EyeThrow
from rsg.core.stamp import Stamp
from rsg.core.units import Facing, Vec3, yaw_delta
from rsg.core.version import TICKS_PER_SECOND

from ..detector.camera import CameraModel
from .colour import EYE_SPRITE, PURPLE_PARTICLES, ColourBook
from .frame_ops import downscale


@dataclass(frozen=True)
class EyeConfig:
    """Tuning parameters (pixels / frames, not game facts)."""

    scale: int = 2
    min_area_small_px: int = 4
    max_area_frac: float = 0.02  # of the reduced frame
    min_fill: float = 0.3
    open_px: int = 3  # morphological opening at the reduced scale: removes strokes thinner than ~open_px * scale
    window_mult: float = 3.0  # particle window = window_mult x sprite size on each side
    min_particle_support: float = 0.01  # particle pixels / window pixels
    max_jump_frac: float = 0.15  # of frame height between consecutive frames
    still_px: float = 2.0
    hover_frames: int = 4
    vanish_frames: int = 3
    lost_frames: int = 6
    persist_frames: int = 3
    drop_px: float = 4.0
    min_flight_samples: int = 4
    min_slope_deg_s: float = 1.0
    min_delta_deg: float = 0.5
    hold_frames: int = 40  # how long a finished throw keeps being reported
    max_samples: int = 200
    fov_rel_error: float = 0.005  # relative FOV calibration error (alignment error budget)
    facing_quantum_deg: float = 0.1  # F3 shows yaw / pitch to one decimal (validate on the practice mod)
    out_of_view_frames: int = 200  # consecutive frames with the eye's direction out of view before UNKNOWN


@dataclass(frozen=True)
class EyeCandidate:
    center_px: tuple[float, float]
    size_px: float
    particle_support: float
    has_particles: bool
    confidence: float


class EyeSpriteDetector:
    def __init__(self, book: ColourBook, config: EyeConfig | None = None) -> None:
        self.book = book
        self.cfg = config or EyeConfig()

    @property
    def available(self) -> bool:
        return EYE_SPRITE in self.book

    def detect(self, bgr: np.ndarray, keep: np.ndarray | None = None) -> EyeCandidate | None:
        sprite_m = self.book.get(EYE_SPRITE)
        if sprite_m is None:
            return None
        cfg = self.cfg
        small = downscale(bgr, cfg.scale)
        h, w = small.shape[:2]
        sm = sprite_m.mask(small)
        if keep is not None:
            sm = cv2.bitwise_and(sm, cv2.resize(keep, (w, h), interpolation=cv2.INTER_NEAREST))
        sm = cv2.morphologyEx(sm, cv2.MORPH_OPEN, np.ones((cfg.open_px, cfg.open_px), np.uint8))
        if not sm.any():
            return None
        part_m = self.book.get(PURPLE_PARTICLES)
        pm = part_m.mask(small) if part_m is not None else None
        n, labels, stats, cents = cv2.connectedComponentsWithStats(sm, connectivity=8)
        best: EyeCandidate | None = None
        best_score = -1.0
        max_area = cfg.max_area_frac * h * w
        for i in range(1, n):
            x, y, rw, rh, area = (int(v) for v in stats[i])
            if area < cfg.min_area_small_px or area > max_area:
                continue
            if area / float(rw * rh) < cfg.min_fill:
                continue
            size = max(rw, rh)
            support = 0.0
            if pm is not None:
                r = int(math.ceil(cfg.window_mult * size))
                x0, y0 = max(0, x - r), max(0, y - r)
                x1, y1 = min(w, x + rw + r), min(h, y + rh + r)
                win = pm[y0:y1, x0:x1]
                support = float((win > 0).sum()) / float(max(1, win.size))
            has_p = pm is not None and support >= cfg.min_particle_support
            score = area * (1.0 + 20.0 * support)
            if score > best_score:
                best_score = score
                base = sprite_m.confidence_scale
                conf = base * (0.85 if has_p else 0.45)
                cx, cy = cents[i]
                best = EyeCandidate(
                    center_px=((float(cx) + 0.5) * cfg.scale, (float(cy) + 0.5) * cfg.scale),
                    size_px=float(size * cfg.scale),
                    particle_support=support,
                    has_particles=has_p,
                    confidence=max(0.05, min(0.95, conf)),
                )
        return best


@dataclass
class _ThrowState:
    throw_id: int
    thrown_from: Vec3 | None
    samples: list[EyeSample] = field(default_factory=list)
    elev: list[tuple[float, float]] = field(default_factory=list)  # (t, elevation_deg) during flight
    phase: str = "flight"  # flight | hover
    last_px: tuple[float, float] | None = None
    last_ang: tuple[float, float] | None = None  # world (yaw, pitch) of the last sprite ray
    hover_px: tuple[float, float] | None = None
    hover_ang: tuple[float, float] | None = None
    still: int = 0
    missing: int = 0
    out_of_view: int = 0
    no_particle: int = 0
    fell: bool = False
    behaviour: EyeBehaviour = EyeBehaviour.UNKNOWN
    aligned: Facing | None = None
    align_err: float | None = None
    best_offset: float | None = None


def _angle_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Approximate angular distance (deg) between two (yaw, pitch) directions."""
    dy = yaw_delta(a[0], b[0]) * math.cos(math.radians((a[1] + b[1]) / 2.0))
    return math.hypot(dy, b[1] - a[1])


class EyeThrowTracker:
    """Frame-to-frame thrown-eye tracker producing ``EyeThrow`` payloads."""

    def __init__(self, config: EyeConfig | None = None) -> None:
        self.cfg = config or EyeConfig()
        self._next_id = 1
        self._state: _ThrowState | None = None
        self._final: EyeThrow | None = None
        self._hold = 0
        self._last_tick: int | None = None
        self._last_facing: Facing | None = None

    @property
    def active(self) -> bool:
        return self._state is not None

    def reset(self) -> None:
        self._state = None
        self._final = None
        self._hold = 0
        self._last_tick = None
        self._last_facing = None

    # -- helpers ------------------------------------------------------------------------------------
    @staticmethod
    def _t(stamp: Stamp) -> float:
        """Game seconds when the tick estimate is known (pauses excluded), else wall seconds."""
        return stamp.tick / TICKS_PER_SECOND if stamp.tick is not None else stamp.wall

    @staticmethod
    def _world(camera: CameraModel | None, facing: Facing | None, px: tuple[float, float]) -> tuple[float, float] | None:
        if camera is None or facing is None:
            return None
        off = camera.pixel_to_offsets(px[0], px[1], facing)
        if off.world_yaw is None or off.world_pitch is None:
            return None
        return off.world_yaw, off.world_pitch

    def _elevation(self, camera: CameraModel | None, facing: Facing | None, px: tuple[float, float]) -> float | None:
        if camera is None:
            return None
        off = camera.pixel_to_offsets(px[0], px[1], facing)
        if off.world_pitch is not None:
            return -off.world_pitch
        return -off.pitch_offset_deg

    def _sample(self, stamp: Stamp, camera: CameraModel | None, facing: Facing | None, px: tuple[float, float]) -> EyeSample:
        yaw_off = pitch_off = None
        if camera is not None:
            off = camera.pixel_to_offsets(px[0], px[1], facing)
            yaw_off, pitch_off = off.yaw_offset_deg, off.pitch_offset_deg
        return EyeSample(stamp=stamp, center_px=px, yaw_offset_deg=yaw_off, pitch_offset_deg=pitch_off)

    def _motion(
        self,
        prev_px: tuple[float, float] | None,
        prev_ang: tuple[float, float] | None,
        px: tuple[float, float],
        ang: tuple[float, float] | None,
        camera: CameraModel | None,
    ) -> float | None:
        """Motion since the previous sample in PIXEL-EQUIVALENT units (world angle / pixel angle when known)."""
        if prev_ang is not None and ang is not None and camera is not None:
            return _angle_between(prev_ang, ang) / max(camera.pixel_angle_deg(), 1e-9)
        if prev_px is None:
            return None
        return math.hypot(px[0] - prev_px[0], px[1] - prev_px[1])

    def _in_view(self, camera: CameraModel | None, facing: Facing | None, ang: tuple[float, float] | None) -> bool | None:
        """Would the eye's last world direction be on screen now? None when unknown."""
        if camera is None or facing is None or ang is None:
            return None
        d = Facing(ang[0], ang[1]).direction()
        p = camera.project_point(Vec3(0.0, 0.0, 0.0), facing, Vec3(100.0 * d.x, 100.0 * d.y, 100.0 * d.z))
        if p is None:
            return False
        return 0.0 <= p[0] < camera.width and 0.0 <= p[1] < camera.height

    def _behaviour(self, st: _ThrowState) -> EyeBehaviour:
        cfg = self.cfg
        pts = st.elev
        if len(pts) < cfg.min_flight_samples:
            return EyeBehaviour.UNKNOWN
        half = pts[len(pts) // 2 :]
        if len(half) < 2:
            return EyeBehaviour.UNKNOWN
        t = np.array([p[0] for p in half], dtype=np.float64)
        e = np.array([p[1] for p in half], dtype=np.float64)
        if float(t.max() - t.min()) <= 0:
            return EyeBehaviour.UNKNOWN
        slope = float(np.polyfit(t - t.mean(), e, 1)[0])
        delta = float(e[-1] - e[0])
        if slope >= cfg.min_slope_deg_s and delta >= cfg.min_delta_deg:
            return EyeBehaviour.RISING
        if slope <= -cfg.min_slope_deg_s and delta <= -cfg.min_delta_deg:
            return EyeBehaviour.SINKING
        return EyeBehaviour.UNKNOWN

    def _payload(self, st: _ThrowState, outcome: EyeOutcome) -> EyeThrow:
        return EyeThrow(
            throw_id=st.throw_id,
            thrown_from=st.thrown_from,
            aligned_facing=st.aligned,
            alignment_error_deg=st.align_err,
            samples=tuple(st.samples[-self.cfg.max_samples :]),
            behaviour=st.behaviour,
            outcome=outcome,
        )

    def _finish(self, st: _ThrowState, outcome: EyeOutcome) -> EyeThrow:
        if st.phase == "flight":
            st.behaviour = self._behaviour(st)
        final = self._payload(st, outcome)
        self._state = None
        self._final = final
        self._hold = self.cfg.hold_frames
        return final

    def _align(
        self, st: _ThrowState, camera: CameraModel | None, facing: Facing | None, prev_facing: Facing | None, cand: EyeCandidate
    ) -> None:
        if camera is None or facing is None:
            return
        off = camera.pixel_to_offsets(cand.center_px[0], cand.center_px[1], facing)
        mag = math.hypot(off.yaw_offset_deg, off.pitch_offset_deg)
        if st.best_offset is not None and mag > st.best_offset:
            return
        if off.world_yaw is None or off.world_pitch is None:
            return
        st.best_offset = mag
        st.aligned = Facing(off.world_yaw, off.world_pitch)
        pix = camera.pixel_angle_deg()
        centroid_sigma_px = 0.5 + cand.size_px / (2.0 * math.sqrt(max(cand.size_px, 1.0)))
        quantum = self.cfg.facing_quantum_deg / math.sqrt(12.0)
        lag = _angle_between((prev_facing.yaw, prev_facing.pitch), (facing.yaw, facing.pitch)) if prev_facing is not None else 0.0
        st.align_err = math.sqrt(
            (centroid_sigma_px * pix) ** 2 + (mag * self.cfg.fov_rel_error) ** 2 + 2.0 * quantum**2 + lag**2
        )

    # -- main ----------------------------------------------------------------------------------------------
    def update(
        self,
        cand: EyeCandidate | None,
        stamp: Stamp,
        *,
        camera: CameraModel | None,
        facing: Facing | None,
        position: Vec3 | None,
        frame_height: int,
    ) -> EyeThrow | None:
        """Advance one frame. Returns the current (or recently finished) throw, or None."""
        cfg = self.cfg
        if stamp.tick is not None and self._last_tick is not None and stamp.tick == self._last_tick:
            # no game time passed (paused world / repeated frame): nothing can have moved
            return self._payload(self._state, EyeOutcome.IN_FLIGHT) if self._state is not None else (self._final if self._hold > 0 else None)
        if stamp.tick is not None:
            self._last_tick = stamp.tick
        prev_facing = self._last_facing
        self._last_facing = facing
        st = self._state
        if st is None:
            if cand is not None and cand.has_particles:
                st = _ThrowState(throw_id=self._next_id, thrown_from=position)
                self._next_id += 1
                self._state = st
                self._final = None
                self._hold = 0
                self._observe(st, cand, stamp, camera, facing, prev_facing)
                return self._payload(st, EyeOutcome.IN_FLIGHT)
            if self._final is not None and self._hold > 0:
                self._hold -= 1
                return self._final
            self._final = None
            return None

        ang = self._world(camera, facing, cand.center_px) if cand is not None else None
        near = False
        if cand is not None:
            motion = self._motion(st.last_px, st.last_ang, cand.center_px, ang, camera)
            if motion is None:
                near = True
            elif ang is not None and st.last_ang is not None and camera is not None:
                near = _angle_between(st.last_ang, ang) <= cfg.max_jump_frac * camera.vfov_deg
            else:
                near = motion <= cfg.max_jump_frac * frame_height
        if not near:
            if self._in_view(camera, facing, st.last_ang) is False:
                st.out_of_view += 1  # turned away: the eye is not visible, not gone
                if st.out_of_view >= cfg.out_of_view_frames:
                    return self._finish(st, EyeOutcome.UNKNOWN)
                return self._payload(st, EyeOutcome.IN_FLIGHT)
            st.missing += 1
            if st.phase == "hover" and st.missing >= cfg.vanish_frames:
                return self._finish(st, EyeOutcome.DROPPED if st.fell else EyeOutcome.SHATTERED)
            if st.phase == "flight" and st.missing >= cfg.lost_frames:
                return self._finish(st, EyeOutcome.UNKNOWN)
            return self._payload(st, EyeOutcome.IN_FLIGHT)

        if cand is None:  # unreachable: ``near`` implies a candidate
            return self._payload(st, EyeOutcome.IN_FLIGHT)
        st.missing = 0
        st.out_of_view = 0
        if st.phase == "hover" and not cand.has_particles:
            st.no_particle += 1
            if self._dropped_below_hover(st, cand.center_px, ang, camera):
                st.fell = True
            st.samples.append(self._sample(stamp, camera, facing, cand.center_px))
            st.last_px, st.last_ang = cand.center_px, ang
            if st.no_particle >= cfg.persist_frames:
                return self._finish(st, EyeOutcome.DROPPED)
            return self._payload(st, EyeOutcome.IN_FLIGHT)
        self._observe(st, cand, stamp, camera, facing, prev_facing, ang)
        return self._payload(st, EyeOutcome.IN_FLIGHT)

    def _dropped_below_hover(
        self, st: _ThrowState, px: tuple[float, float], ang: tuple[float, float] | None, camera: CameraModel | None
    ) -> bool:
        cfg = self.cfg
        if st.hover_ang is not None and ang is not None and camera is not None:
            return ang[1] - st.hover_ang[1] >= cfg.drop_px * camera.pixel_angle_deg()  # pitch grows downward
        if st.hover_px is not None:
            return px[1] - st.hover_px[1] >= cfg.drop_px
        return False

    def _observe(
        self,
        st: _ThrowState,
        cand: EyeCandidate,
        stamp: Stamp,
        camera: CameraModel | None,
        facing: Facing | None,
        prev_facing: Facing | None,
        ang: tuple[float, float] | None = None,
    ) -> None:
        cfg = self.cfg
        if ang is None:
            ang = self._world(camera, facing, cand.center_px)
        motion = self._motion(st.last_px, st.last_ang, cand.center_px, ang, camera)
        if motion is not None:
            st.still = st.still + 1 if motion <= cfg.still_px else 0
        st.last_px, st.last_ang = cand.center_px, ang
        st.samples.append(self._sample(stamp, camera, facing, cand.center_px))
        if st.phase == "flight":
            el = self._elevation(camera, facing, cand.center_px)
            if el is not None:  # no camera model: behaviour stays UNKNOWN
                st.elev.append((self._t(stamp), el))
            if st.still >= cfg.hover_frames:
                # the still frames belong to the hover, not the flight
                st.elev = st.elev[: max(1, len(st.elev) - cfg.hover_frames)]
                st.behaviour = self._behaviour(st)
                st.phase = "hover"
                st.hover_px, st.hover_ang = cand.center_px, ang
        if st.phase == "hover":
            self._align(st, camera, facing, prev_facing, cand)
