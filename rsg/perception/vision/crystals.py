"""End crystals on pillar tops.

With F3+B on, a crystal is a non-living, roughly cubic white wireframe (its size comes from
the facts ``entity.end_crystal.width`` / ``.height``); the hitbox classifier names it
``entity.minecraft.end_crystal``. This module adds the context the crystal skills gate on:

* ``on_pillar``: the strip below the box is mostly obsidian (``obsidian`` colour model);
* ``caged``: iron-bar pixels (``iron_bars`` colour model) surround the box (the two caged
  pillars need the ``endgame.caged_crystal`` procedure, never melee).

An UNKNOWN value is explicit, never an absent tag (an absent tag would read as "checked,
not caged"):

* ``pillar_unknown``: no ``obsidian`` model, or the strip below the box is out of frame;
* ``cage_unknown``: no ``iron_bars`` model, or the box is shorter than
  ``cage_min_box_px`` (bars are sub-pixel at range), or the ring is out of frame.

So a crystal carries exactly one of {``on_pillar``, ``pillar_unknown``, neither = checked,
not on a pillar} and one of {``caged``, ``cage_unknown``, neither = checked, not caged}.
:func:`count_crystals` reports how many crystal detections a frame holds, which the
skills fuse over a sweep; it is not a count of crystals alive.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import cv2
import numpy as np

from rsg.core.observation import Detection

from .colour import IRON_BARS, OBSIDIAN, ColourBook

CRYSTAL_CLS = "entity.minecraft.end_crystal"


@dataclass(frozen=True)
class CrystalConfig:
    pillar_strip_mult: float = 2.0  # strip below the box, in box heights
    pillar_min_frac: float = 0.3
    cage_margin_mult: float = 0.5  # ring around the box, in box sizes
    cage_min_frac: float = 0.06
    cage_min_box_px: int = 16  # below this box height iron bars cannot be resolved
    pillar_min_strip_frac: float = 0.5  # the in-frame strip must be at least this fraction of its nominal height


class CrystalAnnotator:
    def __init__(self, book: ColourBook, config: CrystalConfig | None = None) -> None:
        self.book = book
        self.cfg = config or CrystalConfig()

    def annotate(self, det: Detection, bgr: np.ndarray) -> Detection:
        if det.cls != CRYSTAL_CLS or det.bbox_px is None:
            return det
        cfg = self.cfg
        h_img, w_img = bgr.shape[:2]
        x0, y0, x1, y1 = det.bbox_px
        bw, bh = max(1, x1 - x0), max(1, y1 - y0)
        tags = list(det.tags)
        obs = self.book.get(OBSIDIAN)
        pillar: str | None = "pillar_unknown"
        if obs is not None:
            nominal = int(cfg.pillar_strip_mult * bh)
            sy0, sy1 = min(h_img, y1), min(h_img, y1 + nominal)
            sx0, sx1 = max(0, x0), min(w_img, x1)
            if sy1 > sy0 and sx1 > sx0 and (sy1 - sy0) >= cfg.pillar_min_strip_frac * max(1, nominal):
                strip = bgr[sy0:sy1, sx0:sx1]
                frac = float((obs.mask(strip) > 0).mean())
                pillar = "on_pillar" if frac >= cfg.pillar_min_frac else None
        if pillar is not None:
            tags.append(pillar)
        bars = self.book.get(IRON_BARS)
        cage: str | None = "cage_unknown"
        if bars is not None and bh >= cfg.cage_min_box_px:
            mx, my = int(cfg.cage_margin_mult * bw), int(cfg.cage_margin_mult * bh)
            rx0, ry0 = max(0, x0 - mx), max(0, y0 - my)
            rx1, ry1 = min(w_img, x1 + mx), min(h_img, y1 + my)
            if rx1 > rx0 and ry1 > ry0:
                region = bgr[ry0:ry1, rx0:rx1]
                m = bars.mask(region) > 0
                inner = np.zeros_like(m)
                inner[max(0, y0 - ry0) : y1 - ry0, max(0, x0 - rx0) : x1 - rx0] = True
                ring = ~inner
                if ring.any():
                    cage = "caged" if float(m[ring].mean()) >= cfg.cage_min_frac else None
        if cage is not None:
            tags.append(cage)
        if tags == list(det.tags):
            return det
        return det.model_copy(update={"tags": tuple(dict.fromkeys(tags))})


def count_crystals(dets: Iterable[Detection]) -> int:
    return sum(1 for d in dets if d.cls == CRYSTAL_CLS)


def crystal_mask_debug(bgr: np.ndarray, book: ColourBook) -> np.ndarray:
    """Obsidian | iron-bars mask, for calibration screenshots (not used at run time)."""
    h, w = bgr.shape[:2]
    out = np.zeros((h, w), np.uint8)
    for name in (OBSIDIAN, IRON_BARS):
        m = book.get(name)
        if m is not None:
            out = cv2.bitwise_or(out, m.mask(bgr))
    return out
