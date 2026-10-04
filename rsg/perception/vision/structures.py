"""Colour-mass bearings for Nether structures and biomes.

Bastions are built of polished blackstone, fortresses of nether bricks, and the warped
forest is the one teal biome. When enough pixels of one of those materials are in view, the
bearing of their mass is a useful (secondary) cue next to the F3 entity counter and the
pie chart:

    blackstone     -> ``structure.bastion``  (bastion textures only)
    nether_bricks  -> ``structure.fortress``
    warped         -> ``biome.warped_forest``
    basalt         -> ``biome.basalt_deltas`` (an AVOID cue)

Basalt deltas are full of natural blackstone, which a bastion palette also matches, and
they are the most lethal Nether biome. So the bastion cue is gated on basalt: when basalt
mass is at least ``basalt_suppress_ratio`` of the blackstone mass, no ``structure.bastion``
is reported (only ``biome.basalt_deltas``); without a basalt model the bastion detection
carries the tag ``basalt_unchecked`` and half confidence.

:class:`ColourMassBearing` reports, per cue, the largest coherent mass in the frame as a
Detection (bbox, centroid bearing, absolute yaw when the facing is known, no distance)
tagged ``colour_mass``. :class:`BearingAccumulator` fuses such detections over a yaw
sweep into a circular histogram and returns the peak bearing, its strength and spread.

The structure materials need palettes from the jar (or calibration): the uncalibrated
defaults deliberately omit them (dark low-saturation colours are indistinguishable from
shadows by hue). Distance fog limits this cue to near and mid range; it is never used as
proof that a structure exists, only as a bearing to investigate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from rsg.core.observation import Detection
from rsg.core.units import Facing, wrap_degrees

from ..detector.camera import CameraModel
from ..detector.postprocess import make_detection
from .colour import BASALT, BLACKSTONE, NETHER_BRICKS, WARPED, ColourBook
from .frame_ops import downscale

STRUCTURE_CUES: dict[str, str] = {
    BLACKSTONE: "structure.bastion",
    NETHER_BRICKS: "structure.fortress",
    WARPED: "biome.warped_forest",
    BASALT: "biome.basalt_deltas",
}
MASS_TAG = "colour_mass"


@dataclass(frozen=True)
class StructureConfig:
    scale: int = 4
    min_frac: float = 0.004  # of the (unmasked) frame
    min_area_small_px: int = 12
    close_kernel: int = 5
    basalt_suppress_ratio: float = 0.5  # basalt mass >= this x blackstone mass: no bastion bearing
    basalt_unchecked_mult: float = 0.5


class ColourMassBearing:
    def __init__(self, book: ColourBook, config: StructureConfig | None = None) -> None:
        self.book = book
        self.cfg = config or StructureConfig()

    def available_cues(self) -> list[str]:
        return [n for n in STRUCTURE_CUES if n in self.book]

    def detect(
        self, bgr: np.ndarray, camera: CameraModel | None, facing: Facing | None, keep: np.ndarray | None = None
    ) -> list[Detection]:
        cfg = self.cfg
        small = downscale(bgr, cfg.scale)
        h, w = small.shape[:2]
        keep_s = cv2.resize(keep, (w, h), interpolation=cv2.INTER_NEAREST) if keep is not None else None
        usable = float((keep_s > 0).sum()) if keep_s is not None else float(h * w)
        masks: dict[str, np.ndarray] = {}
        totals: dict[str, float] = {}
        for name in STRUCTURE_CUES:
            model = self.book.get(name)
            if model is None:
                continue
            m = model.mask(small)
            if keep_s is not None:
                m = cv2.bitwise_and(m, keep_s)
            masks[name] = m
            totals[name] = float((m > 0).sum())
        out: list[Detection] = []
        kernel = np.ones((cfg.close_kernel, cfg.close_kernel), np.uint8)
        for name, cls in STRUCTURE_CUES.items():
            m = masks.get(name)
            if m is None:
                continue
            model = self.book.get(name)
            assert model is not None
            total = totals[name]
            if usable <= 0 or total / usable < cfg.min_frac:
                continue
            tags: tuple[str, ...] = (MASS_TAG,)
            mult = 1.0
            if name == BLACKSTONE:
                if BASALT not in masks:
                    tags = (MASS_TAG, "basalt_unchecked")
                    mult = cfg.basalt_unchecked_mult
                elif totals[BASALT] >= cfg.basalt_suppress_ratio * total:
                    continue  # blackstone with basalt: a basalt delta, not a bastion
            closed = cv2.morphologyEx(m, cv2.MORPH_CLOSE, kernel)
            n, labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
            if n <= 1:
                continue
            i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            x, y, rw, rh, area = (int(v) for v in stats[i])
            if area < cfg.min_area_small_px:
                continue
            reg = (labels[y : y + rh, x : x + rw] == i) & (m[y : y + rh, x : x + rw] > 0)
            ys, xs = np.nonzero(reg)
            if xs.size == 0:
                continue
            u = (float(xs.mean()) + x + 0.5) * cfg.scale
            v = (float(ys.mean()) + y + 0.5) * cfg.scale
            frac = xs.size / usable
            purity = xs.size / float(area)
            conf = mult * model.confidence_scale * min(0.85, 0.3 + 6.0 * frac + 0.3 * purity)
            bbox = (float(x * cfg.scale), float(y * cfg.scale), float((x + rw) * cfg.scale), float((y + rh) * cfg.scale))
            out.append(make_detection(cls, bbox, camera, facing, confidence=conf, tags=tags, point=(u, v)))
        return out


@dataclass(frozen=True)
class BearingPeak:
    yaw: float
    strength: float  # accumulated weight in the peak window
    spread_deg: float  # circular standard deviation of the weight around the peak
    total: float


class BearingAccumulator:
    """Circular histogram of absolute bearings (one per cue) accumulated over a sweep."""

    def __init__(self, bin_deg: float = 1.0, smooth_bins: int = 3) -> None:
        if bin_deg <= 0 or 360.0 % bin_deg:
            raise ValueError("bin_deg must divide 360")
        self.bin_deg = bin_deg
        self.n = int(round(360.0 / bin_deg))
        self.smooth = smooth_bins
        self.hist = np.zeros(self.n, dtype=np.float64)

    def _bin(self, yaw: float) -> int:
        return int(math.floor((wrap_degrees(yaw) + 180.0) / self.bin_deg)) % self.n

    def _yaw(self, b: float) -> float:
        return wrap_degrees(-180.0 + (b + 0.5) * self.bin_deg)

    def add(self, world_yaw: float, weight: float = 1.0) -> None:
        if weight > 0:
            self.hist[self._bin(world_yaw)] += weight

    def add_detection(self, det: Detection) -> bool:
        """Adds a detection with a known absolute yaw (weight = confidence); False otherwise."""
        if det.world_yaw is None:
            return False
        self.add(det.world_yaw, det.confidence)
        return True

    def peak(self, min_total: float = 0.0) -> BearingPeak | None:
        total = float(self.hist.sum())
        if total <= 0 or total < min_total:
            return None
        k = self.smooth
        idx = np.arange(-3 * k, 3 * k + 1) if k > 0 else np.array([0])
        kern = np.exp(-0.5 * (idx / max(k, 1e-9)) ** 2) if k > 0 else np.array([1.0])
        sm = np.zeros_like(self.hist)
        for off, wgt in zip(idx, kern):
            sm += wgt * np.roll(self.hist, int(off))
        b = int(np.argmax(sm))
        # weighted circular mean in a window around the peak
        win = np.arange(b - 3 * max(k, 1), b + 3 * max(k, 1) + 1)
        wts = self.hist[win % self.n]
        if wts.sum() <= 0:
            return None
        ang = np.radians(np.array([self._yaw(i % self.n) for i in win]))
        s, c = float((wts * np.sin(ang)).sum()), float((wts * np.cos(ang)).sum())
        mean = math.degrees(math.atan2(s, c))
        r = math.hypot(s, c) / float(wts.sum())
        spread = math.degrees(math.sqrt(max(0.0, -2.0 * math.log(max(r, 1e-12)))))
        return BearingPeak(yaw=wrap_degrees(mean), strength=float(wts.sum()), spread_deg=spread, total=total)
