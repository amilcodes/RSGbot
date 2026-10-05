"""Classical hazard detection: lava and fire by colour, void edges below the horizon.

Lava and fire
    Colour masks (``lava`` / ``fire`` models of a :class:`ColourBook`) at reduced
    resolution, cleaned morphologically, split into connected regions. Lava and fire
    overlap in colour, so a region matched by both is called FIRE when it is a tall,
    ragged sprite (low fill, taller than wide) and LAVA otherwise. Each region reports
    its NEAREST point: the lowest region pixel on screen, which on a ground plane is the
    closest one. Without the camera pitch or the player's eye height (a fact) the distance
    is ``None``.

    The distance is a LOWER BOUND, measured to a plane ``raised_plane_blocks`` (one block)
    ABOVE the feet: ``(eye_height - raised_plane) / tan(depression)``. Lava flowing across
    the floor at the player's level has its surface up to about one block above the feet,
    so a feet-plane distance (``eye_height / tan``) would read 2-3 times too far there;
    the raised plane is nearer than any lava surface at or below one block above the feet.
    Lava higher than that (on a raised ledge) is NOT bounded: its estimate can still read
    too far, and a nearest point at or above the raised plane's horizon has no distance.
    The eye height passed in should itself be the conservative one (the sneaking eye
    height whenever sneaking may be on).

    A region touching the bottom edge of the frame continues out of view towards the
    player, so its distance is reported as 0.0 (the nearest lava is off-screen and may be
    adjacent) with slightly reduced confidence.

Lava particles
    :class:`LavaParticleDetector` finds small, compact lava/fire-coloured specks (lava pop
    and drip particles, a few pixels each) at half resolution, away from large lava
    regions. They prove hidden lava nearby but carry no distance: each yields a LAVA
    observation with ``distance_est=None`` and low confidence.

Void edges (The End)
    Needs a ``void`` colour model from machine calibration (the End sky and obsidian are
    both near-black, so no uncalibrated default exists) and the camera pitch (the horizon
    row). Void-coloured regions BELOW the horizon are terrain gaps; the lowest row of each
    is the edge, at FEET-plane distance (an edge at or below the feet level reads nearer
    than it is). A region touching the bottom edge of the frame gives distance 0.0.

Drops in general (an edge with a fall behind it) are not classically detectable from a
single frame; the learned detector's ``hazard.drop`` class covers them when configured.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from rsg.core.observation import HazardKind, HazardObservation
from rsg.core.units import Facing, Vec3

from ..detector.camera import CameraModel
from .colour import FIRE, LAVA, MAGMA, VOID, ColourBook
from .frame_ops import downscale


@dataclass(frozen=True)
class HazardConfig:
    """Tuning parameters (pixels, not game facts)."""

    scale: int = 4  # colour work at 1/scale resolution
    min_area_small_px: int = 6  # minimum region area at the reduced resolution
    max_regions: int = 12
    fire_max_fill: float = 0.55
    fire_min_aspect: float = 0.8
    void_min_area_small_px: int = 30
    raised_plane_blocks: float = 1.0  # lava / fire / magma distances use a plane this far above the feet (geometry margin)
    bottom_margin_small_px: int = 1  # a region this close to the frame bottom (reduced px) touches it
    edge_confidence_mult: float = 0.85
    particle_scale: int = 2
    particle_max_area_small_px: int = 16  # specks at most this big (at 1/particle_scale resolution)
    particle_exclusion_px: int = 6  # specks this close to a large lava region belong to it
    particle_confidence: float = 0.35  # times the colour model's confidence scale
    max_particles: int = 8


@dataclass(frozen=True)
class HazardRegion:
    kind: HazardKind
    bbox: tuple[float, float, float, float]  # full-resolution pixels
    nearest_px: tuple[float, float]
    area_px: float
    confidence: float
    touches_bottom: bool = False  # continues below the frame, towards the player


class LavaFireDetector:
    def __init__(self, book: ColourBook, config: HazardConfig | None = None) -> None:
        self.book = book
        self.cfg = config or HazardConfig()

    @property
    def available(self) -> bool:
        return LAVA in self.book or FIRE in self.book

    def regions(self, bgr: np.ndarray, keep: np.ndarray | None = None) -> list[HazardRegion]:
        cfg = self.cfg
        small = downscale(bgr, cfg.scale)
        h, w = small.shape[:2]
        lava_m = self.book.get(LAVA)
        fire_m = self.book.get(FIRE)
        magma_m = self.book.get(MAGMA)
        zeros = np.zeros((h, w), np.uint8)
        lava = lava_m.mask(small) if lava_m is not None else zeros
        fire = fire_m.mask(small) if fire_m is not None else zeros
        magma = magma_m.mask(small) if magma_m is not None else zeros
        if keep is not None:
            k = cv2.resize(keep, (w, h), interpolation=cv2.INTER_NEAREST)
            lava, fire, magma = (cv2.bitwise_and(m, k) for m in (lava, fire, magma))
        raw = cv2.bitwise_or(cv2.bitwise_or(lava, fire), magma)
        if not raw.any():
            return []
        k3 = np.ones((3, 3), np.uint8)
        union = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, k3)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(union, connectivity=8)
        out: list[HazardRegion] = []
        for i in range(1, n):
            x, y, rw, rh, area = (int(v) for v in stats[i])
            if area < cfg.min_area_small_px:
                continue
            reg = labels[y : y + rh, x : x + rw] == i
            n_lava = int((lava[y : y + rh, x : x + rw] > 0)[reg].sum())
            n_fire = int((fire[y : y + rh, x : x + rw] > 0)[reg].sum())
            n_magma = int((magma[y : y + rh, x : x + rw] > 0)[reg].sum())
            fill = int((raw[y : y + rh, x : x + rw] > 0)[reg].sum()) / float(rw * rh)  # before closing
            ragged_tall = fill <= cfg.fire_max_fill and rh / max(rw, 1) >= cfg.fire_min_aspect
            if n_magma > max(n_lava, n_fire):
                kind, model = HazardKind.MAGMA, magma_m
            elif n_fire > 0 and (n_fire >= n_lava or ragged_tall):
                kind, model = HazardKind.FIRE, fire_m
            else:
                kind, model = HazardKind.LAVA, lava_m
            ys, xs = np.nonzero(reg)
            ymax = int(ys.max())
            xs_bottom = xs[ys == ymax]
            u = (float(np.median(xs_bottom)) + x + 0.5) * cfg.scale
            v = (ymax + y + 0.5) * cfg.scale
            purity = max(n_lava, n_fire, n_magma) / float(area)
            size_term = min(1.0, area / (cfg.min_area_small_px * 6.0))
            base = model.confidence_scale if model is not None else 0.5
            conf = max(0.2, min(0.95, base * (0.5 + 0.3 * size_term + 0.2 * purity)))
            out.append(
                HazardRegion(
                    kind=kind,
                    bbox=(x * cfg.scale, y * cfg.scale, (x + rw) * cfg.scale, (y + rh) * cfg.scale),
                    nearest_px=(u, v),
                    area_px=float(area * cfg.scale * cfg.scale),
                    confidence=conf,
                    touches_bottom=ymax + y >= h - 1 - cfg.bottom_margin_small_px,
                )
            )
        out.sort(key=lambda r: -r.nearest_px[1])  # lowest on screen (nearest on the ground) first
        return out[: cfg.max_regions]


class VoidEdgeDetector:
    def __init__(self, book: ColourBook, config: HazardConfig | None = None) -> None:
        self.book = book
        self.cfg = config or HazardConfig()

    @property
    def available(self) -> bool:
        return VOID in self.book

    def regions(self, bgr: np.ndarray, camera: CameraModel, facing: Facing | None, keep: np.ndarray | None = None) -> list[HazardRegion]:
        model = self.book.get(VOID)
        if model is None or facing is None:
            return []
        horizon = camera.offsets_to_pixel(0.0, -facing.pitch, pitch=facing.pitch)
        cfg = self.cfg
        small = downscale(bgr, cfg.scale)
        h, w = small.shape[:2]
        if horizon is None:
            start = 0 if facing.pitch > 0 else h  # looking straight down / up
        else:
            start = int(math.ceil(horizon[1] / cfg.scale)) + 1
        start = max(0, min(h, start))
        if start >= h:
            return []
        m = model.mask(small)
        m[:start, :] = 0
        if keep is not None:
            m = cv2.bitwise_and(m, cv2.resize(keep, (w, h), interpolation=cv2.INTER_NEAREST))
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        out: list[HazardRegion] = []
        n, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        for i in range(1, n):
            x, y, rw, rh, area = (int(v) for v in stats[i])
            if area < cfg.void_min_area_small_px:
                continue
            reg = labels[y : y + rh, x : x + rw] == i
            ys, xs = np.nonzero(reg)
            ymax = int(ys.max())
            u = (float(np.median(xs[ys == ymax])) + x + 0.5) * cfg.scale
            v = (ymax + y + 0.5) * cfg.scale
            out.append(
                HazardRegion(
                    kind=HazardKind.VOID,
                    bbox=(x * cfg.scale, y * cfg.scale, (x + rw) * cfg.scale, (y + rh) * cfg.scale),
                    nearest_px=(u, v),
                    area_px=float(area * cfg.scale * cfg.scale),
                    confidence=max(0.2, min(0.9, model.confidence_scale * 0.8)),
                    touches_bottom=ymax + y >= h - 1 - cfg.bottom_margin_small_px,
                )
            )
        out.sort(key=lambda r: -r.nearest_px[1])
        return out[: cfg.max_regions]


class LavaParticleDetector:
    """Small lava / fire-coloured specks (lava pop and drip particles) away from lava surfaces.

    Works at ``1/particle_scale`` resolution by SUBSAMPLING (not area averaging, which would
    dilute a 3-pixel speck below the colour test). Components larger than
    ``particle_max_area_small_px`` are lava surfaces; specks within
    ``particle_exclusion_px`` of them are their fringe and are dropped. Torches and other
    small emissive sprites can match too, which is why the observations carry low
    confidence and no distance.
    """

    def __init__(self, book: ColourBook, config: HazardConfig | None = None) -> None:
        self.book = book
        self.cfg = config or HazardConfig()

    @property
    def available(self) -> bool:
        return LAVA in self.book or FIRE in self.book

    def specks(self, bgr: np.ndarray, keep: np.ndarray | None = None) -> list[HazardRegion]:
        cfg = self.cfg
        s = max(1, cfg.particle_scale)
        small = np.ascontiguousarray(bgr[::s, ::s])
        h, w = small.shape[:2]
        m = np.zeros((h, w), np.uint8)
        models = [mm for mm in (self.book.get(LAVA), self.book.get(FIRE)) if mm is not None]
        if not models:
            return []
        for mm in models:
            m = cv2.bitwise_or(m, mm.mask(small))
        if keep is not None:
            m = cv2.bitwise_and(m, np.ascontiguousarray(keep[::s, ::s][:h, :w]))
        if not m.any():
            return []
        n, labels, stats, cents = cv2.connectedComponentsWithStats(m, connectivity=8)
        large = np.zeros((h, w), np.uint8)
        big_ids = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] > cfg.particle_max_area_small_px]
        if big_ids:
            large[np.isin(labels, np.asarray(big_ids, dtype=np.int32))] = 255
            k = 2 * cfg.particle_exclusion_px + 1
            large = cv2.dilate(large, np.ones((k, k), np.uint8))
        base = max((mm.confidence_scale for mm in models), default=0.5)
        conf = max(0.05, min(0.6, base * cfg.particle_confidence))
        out: list[HazardRegion] = []
        for i in range(1, n):
            x, y, rw, rh, area = (int(v) for v in stats[i])
            if area > cfg.particle_max_area_small_px:
                continue
            if large[y : y + rh, x : x + rw].any():
                continue
            cx, cy = cents[i]
            out.append(
                HazardRegion(
                    kind=HazardKind.LAVA,
                    bbox=(x * s, y * s, (x + rw) * s, (y + rh) * s),
                    nearest_px=((float(cx) + 0.5) * s, (float(cy) + 0.5) * s),
                    area_px=float(area * s * s),
                    confidence=conf,
                )
            )
        out.sort(key=lambda r: -r.nearest_px[1])
        return out[: cfg.max_particles]


def region_to_observation(
    region: HazardRegion,
    camera: CameraModel | None,
    facing: Facing | None,
    *,
    eye_height: float | None,
    eye_position: Vec3 | None,
    plane_above_feet: float | None = None,
    distance_known: bool = True,
    edge_confidence_mult: float = 0.85,
) -> HazardObservation:
    """HazardObservation for a region's nearest point (bearing, ground distance, position).

    The distance is measured to a plane ``plane_above_feet`` blocks above the feet
    (default: the kind's conservative plane, :func:`plane_above_feet_for`), i.e. a drop of
    ``eye_height - plane`` below the eye; None when that is not positive or the point is
    at or above that plane's horizon. A region that touches the frame bottom reports 0.0
    whatever the camera state (it continues towards the player out of view). ``distance_known=False`` (particles)
    reports a bearing only.
    """
    yaw_off = None
    dist = None
    pos = None
    conf = region.confidence
    if camera is not None:
        u, v = region.nearest_px
        yaw_off = camera.pixel_to_offsets(u, v, facing).yaw_offset_deg
        if distance_known and eye_height is not None:
            plane = plane_above_feet if plane_above_feet is not None else plane_above_feet_for(region.kind)
            drop = eye_height - plane
            if drop > 0:
                dist = camera.ground_distance(u, v, facing, drop)
                if eye_position is not None and facing is not None:
                    pos = camera.ground_point(eye_position, u, v, facing, drop)
    if distance_known and region.touches_bottom:
        dist = 0.0  # lower bound: the region continues below the frame, towards the player
        conf = conf * edge_confidence_mult
    return HazardObservation(
        kind=region.kind,
        yaw_offset_deg=yaw_off,
        distance_est=dist,
        position=pos,
        depth_blocks=None,
        confidence=max(0.0, min(1.0, conf)),
    )


RAISED_PLANE_KINDS = frozenset({HazardKind.LAVA, HazardKind.FIRE, HazardKind.MAGMA})


def plane_above_feet_for(kind: HazardKind, raised_plane_blocks: float = HazardConfig.raised_plane_blocks) -> float:
    """Height above the feet of the plane a hazard's ground distance is measured to.

    Lava, fire and magma: ``raised_plane_blocks`` (their surfaces can be up to a block above
    the feet; the raised plane gives a lower bound). Void edges, drops and others: the feet
    plane (0.0); an edge below the feet then reads nearer than it is.
    """
    return raised_plane_blocks if kind in RAISED_PLANE_KINDS else 0.0
