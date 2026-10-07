"""Classical hazard detection: lava and fire by colour, void edges below the horizon.

Lava, fire and magma
    Candidate colour masks (``lava`` / ``fire`` / ``magma`` models of a :class:`ColourBook`)
    on every ``scale``-th pixel, closed morphologically and split into connected regions.
    Each region must then match the texture's :class:`HazardSignature` (see
    :mod:`.colour`): lava needs the hue (median 8-12.5) and saturation (median >= 222) of
    the lava_still texture over the whole SURFACE around it, so orange terracotta, red
    sandstone, shroomlight, orange wool / concrete, pumpkins and hay are rejected; fire
    needs the deep-orange flame texels AND its white-hot core (torches render brighter
    than fire's orange and are rejected by brightness, pumpkins and honeycomb have no
    white core); magma needs its dark-red base finely mixed with the bright cracks. A
    region failing as a whole is retried on its strictly matching part when that part is
    clearly more saturated than the rest (lava against a duller wall). A region passing
    both lava and fire is FIRE when it carries white / yellow flame pixels or is tall and
    ragged. A thin lava-coloured region inside magma-base pixels is a magma crack. Each
    region reports its NEAREST point: the lowest region pixel on screen, which on a ground
    plane is the closest one. Without the camera pitch or the player's eye height (a fact)
    the distance is ``None``.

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
    adjacent) with slightly reduced confidence. So does a region whose lowest pixels sit on
    an excluded overlay that reaches the frame bottom (the HUD strip): it may continue
    under the hotbar towards the player.

Lava particles
    :class:`LavaParticleDetector` finds small, compact specks in the dripping-lava particle
    colour (a grey sprite tinted 1.0, 0.29, 0.08: hue about 6.6) at half resolution, away
    from large lava regions. Lava EMBER particles use the same yellow / orange / pale
    texels as the torch FLAME particle, so they cannot be told apart in one frame: specks
    with yellow / white flame or petal pixels around them (torches, lanterns, fire tips,
    flowers), lone pixels, and texels of an orange surface are dropped. Specks prove
    hidden lava nearby but carry no distance: each yields a LAVA observation with
    ``distance_est=None`` and low confidence.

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
from typing import Any

import cv2
import numpy as np

from rsg.core.observation import HazardKind, HazardObservation
from rsg.core.units import Facing, Vec3

from ..detector.camera import CameraModel
from .colour import FIRE, LAVA, MAGMA, VOID, ColourBook, HazardSignature, PixelClass, signature_for
from .frame_ops import downscale


@dataclass(frozen=True)
class HazardConfig:
    """Tuning parameters (pixels, not game facts)."""

    scale: int = 4  # colour work on every scale-th pixel (subsampled, so texel colours stay pure)
    min_area_small_px: int = 6  # minimum region area at the reduced resolution
    max_regions: int = 12
    fire_max_fill: float = 0.55
    fire_min_aspect: float = 0.8
    fire_hot_fraction: float = 0.08  # white / yellow flame-core pixels around a region that make it fire
    surface_ring_small_px: int = 2  # the surface around a region (for its median hue / saturation), reduced px
    fallback_contrast_s: float = 22.0  # a strict sub-region must be this much more saturated (median S) than the rest
    crack_base_ring: float = 0.3  # magma-base pixels around a thin lava-coloured region that make it a magma crack
    void_min_area_small_px: int = 30
    raised_plane_blocks: float = 1.0  # lava / fire / magma distances use a plane this far above the feet (geometry margin)
    bottom_margin_small_px: int = 1  # a region this close to the frame bottom (reduced px) touches it
    edge_confidence_mult: float = 0.85
    particle_scale: int = 2
    particle_max_area_small_px: int = 16  # specks at most this big (at 1/particle_scale resolution)
    particle_exclusion_px: int = 6  # specks this close to a large lava region belong to it
    particle_confidence: float = 0.35  # times the colour model's confidence scale
    particle_h: tuple[float, float] = (3.0, 10.5)  # dripping-lava particles: grey sprite tinted (1.0, 0.29, 0.08), hue 6.6
    particle_min_s: int = 200
    particle_min_v: int = 150  # drips render bright (up to 255, brighter than a lava surface can)
    particle_min_px: int = 4  # full-resolution speck pixels needed (2 x 2)
    particle_surface_frac: float = 0.35  # orange material around a speck at least this fraction: a texture texel
    particle_flame_radius: float = 3.0  # x speck size: bright yellow / white flame pixels this close mean a torch / lantern
    max_particles: int = 8


@dataclass(frozen=True)
class HazardRegion:
    kind: HazardKind
    bbox: tuple[float, float, float, float]  # full-resolution pixels
    nearest_px: tuple[float, float]
    area_px: float
    confidence: float
    touches_bottom: bool = False  # continues below the frame (or under the HUD to the frame bottom), towards the player


# flame-core pixels of fire (and torches, lanterns): white-hot or yellow, very bright
_HOT = (PixelClass(h=(0.0, 180.0), s=(0.0, 120.0), v=(225.0, 255.0)), PixelClass(h=(19.0, 34.0), s=(120.0, 255.0), v=(215.0, 255.0)))
_SPECK_SURFACE = PixelClass(h=(3.0, 25.0), s=(110.0, 255.0), v=(110.0, 255.0))  # orange material around a speck
_WHITE_HOT = PixelClass(h=(0.0, 180.0), s=(0.0, 70.0), v=(225.0, 255.0))  # fire's white-hot flame core
_WARM = PixelClass(h=(160.0, 32.0), s=(45.0, 255.0), v=(55.0, 255.0))  # red-orange-yellow surface pixels


def _hot(hsv: np.ndarray) -> np.ndarray:
    return _HOT[0].match(hsv) | _HOT[1].match(hsv)


# around a lava-coloured speck: white flame pixels or yellow flame / petal pixels (torches, lanterns,
# fire tips, dandelions and sunflowers with orange centres) mean "not a particle"
_FLOWER_RED = PixelClass(h=(170.0, 3.0), s=(150.0, 255.0), v=(150.0, 255.0))
"""Pure bright red: the petals of poppies, red tulips and rose bushes (H 0-1 / 179, S ~205, V 190-240).
No lava, fire or dripping-lava texel is this red (lava_still H 8-18, the drip tint H ~6.6), and the
Nether's reds are darker (netherrack V ~111, crimson nylium V ~130). Live S1 2026-10-07 (attempt
162022, 16:30): a rose bush beside the player read as lava 0.6 blocks away (its dark-orange texels,
H 8 S 248 V 116, pass the lava class); the lava alarm, the ledge-guard reflex and every walk down
the only slope stopped on it."""
FLOWER_RED_FRAC = 0.5  # flower-red pixels around a lava-coloured region, per region pixel, that make it a flower

_SPECK_NEIGHBOURS = (PixelClass(h=(0.0, 180.0), s=(0.0, 70.0), v=(225.0, 255.0)), PixelClass(h=(19.0, 34.0), s=(120.0, 255.0), v=(140.0, 255.0)))


def _subsample(img: np.ndarray, step: int) -> np.ndarray:
    o = step // 2
    return np.ascontiguousarray(img[o::step, o::step]) if step > 1 else img


def _circ_median_in(h: np.ndarray, window: tuple[float, float]) -> bool:
    """Is the median hue of ``h`` (OpenCV units) inside ``window`` (lo > hi wraps through red)?"""
    if h.size == 0:
        return False
    lo, hi = window
    if hi - lo >= 180.0:
        return True
    if lo <= hi:
        med = float(np.median(h))
        return lo <= med <= hi
    shifted = (h.astype(np.float32) + 90.0) % 180.0
    med = (float(np.median(shifted)) - 90.0) % 180.0
    return med >= lo or med <= hi


def _model_mask(model: Any, small: np.ndarray, hsv: np.ndarray) -> np.ndarray:
    if model is None:
        return np.zeros(hsv.shape[:2], bool)
    if hasattr(model, "mask_hsv"):
        return model.mask_hsv(hsv) > 0
    return model.mask(small) > 0


@dataclass
class _KindModel:
    kind: HazardKind
    model: Any
    sig: HazardSignature
    cand: np.ndarray  # candidate pixels (the model's mask)


class LavaFireDetector:
    """Lava, fire and magma regions: candidate colour masks, then per-region signature checks.

    The candidates come from the book's models on a subsampled frame (every ``scale``-th
    pixel, so texel colours are not blended). Each connected region must then look like
    the texture (:class:`HazardSignature`): enough class pixels, the median hue and
    saturation of a lava / fire surface, and for magma a fine mix of the dark-red base and
    the bright cracks. A region that fails as a whole is retried on its strictly matching
    sub-regions (a lava pool next to a near-coloured wall). Regions passing both the lava
    and the fire checks are FIRE when they carry white / yellow flame-core pixels or are
    tall and ragged, LAVA otherwise. Magma is checked last, on the pixels not already in
    a lava / fire region (so lava next to netherrack stays lava).
    """

    def __init__(self, book: ColourBook, config: HazardConfig | None = None) -> None:
        self.book = book
        self.cfg = config or HazardConfig()
        self._sigs: dict[str, HazardSignature | None] = {}
        self._magma_base: PixelClass | None = None

    @property
    def available(self) -> bool:
        return LAVA in self.book or FIRE in self.book

    def signature(self, name: str) -> HazardSignature | None:
        if name not in self._sigs:
            self._sigs[name] = signature_for(name, self.book.get(name))
        return self._sigs[name]

    # -- region checks ----------------------------------------------------------------------------------------
    @staticmethod
    def _passes(sig: HazardSignature, cls_px: np.ndarray, hsv_px: np.ndarray, area: int, surface_px: np.ndarray | None = None, white_frac: float = 1.0) -> float | None:
        """Fraction of the region in the class when the region passes the signature, else None.

        The median hue / saturation are taken over ``surface_px`` (the warm pixels of the
        surface around the region) when the signature asks for it, else over the class pixels.
        """
        n = int(cls_px.sum())
        if n == 0 or area <= 0:
            return None
        frac = n / float(area)
        if frac < sig.min_fraction:
            return None
        if white_frac < sig.white_min:
            return None  # fire without its white-hot flame core
        sel = surface_px if (sig.surface_stats and surface_px is not None and len(surface_px)) else hsv_px[cls_px]
        if not _circ_median_in(sel[:, 0], sig.median_h):
            return None
        if sig.median_s_min > 0 and float(np.median(sel[:, 1])) < sig.median_s_min:
            return None
        return frac

    def _magma_passes(self, sig: HazardSignature, hsv_px: np.ndarray, area: int, cand_px: np.ndarray) -> float | None:
        if sig.base is None:  # a palette / HSV model: its own mask is the class
            return self._passes(sig, cand_px, hsv_px, area)
        crack = sig.pixel.match(hsv_px)
        base = sig.base.match(hsv_px)
        fb, fc = base.sum() / float(area), crack.sum() / float(area)
        if fb < sig.base_fraction or not (sig.crack_fraction[0] <= fc <= sig.crack_fraction[1]):
            return None
        if (fb + fc) < sig.min_fraction:
            return None
        if not _circ_median_in(hsv_px[crack][:, 0], sig.median_h):
            return None
        return float(fb + fc)

    def _region(self, kind: HazardKind, model: Any, x: int, y: int, reg: np.ndarray, h: int, frac: float, excluded: np.ndarray | None) -> HazardRegion:
        cfg = self.cfg
        s = cfg.scale
        rh, rw = reg.shape
        ys, xs = np.nonzero(reg)
        ymax = int(ys.max())
        xs_bottom = xs[ys == ymax]
        u = (float(np.median(xs_bottom)) + x + 0.5) * s
        v = (ymax + y + 0.5) * s
        area = int(reg.sum())
        size_term = min(1.0, area / (cfg.min_area_small_px * 6.0))
        base = model.confidence_scale if model is not None else 0.5
        conf = max(0.2, min(0.95, base * (0.5 + 0.3 * size_term + 0.2 * min(1.0, frac))))
        bottom = ymax + y >= h - 1 - cfg.bottom_margin_small_px
        if not bottom and excluded is not None:
            # the region continues under an overlay that reaches the frame bottom (the HUD)
            yb = ymax + y + 1
            cols = np.unique(xs_bottom + x)
            if yb < h and any(bool(excluded[yb:, c].all()) for c in cols):
                bottom = True
        return HazardRegion(
            kind=kind,
            bbox=(x * s, y * s, (x + rw) * s, (y + rh) * s),
            nearest_px=(u, v),
            area_px=float(area * s * s),
            confidence=conf,
            touches_bottom=bottom,
        )

    def _classify(
        self,
        lava: _KindModel | None,
        fire: _KindModel | None,
        hsv_px: np.ndarray,
        sub_lava: np.ndarray,
        sub_fire: np.ndarray,
        area: int,
        ragged_tall: bool,
        hot_frac: float,
        surface_px: np.ndarray | None = None,
        white_frac: float = 0.0,
    ) -> tuple[_KindModel, float] | None:
        lf = self._passes(lava.sig, sub_lava, hsv_px, area, surface_px, white_frac) if lava is not None else None
        ff = self._passes(fire.sig, sub_fire, hsv_px, area, surface_px, white_frac) if fire is not None else None
        if lf is None and ff is None:
            return None
        if lf is not None and ff is not None:
            assert lava is not None and fire is not None
            fire_like = hot_frac >= self.cfg.fire_hot_fraction or ragged_tall or int(sub_fire.sum()) > int(sub_lava.sum())
            return (fire, ff) if fire_like else (lava, lf)
        if lf is not None:
            assert lava is not None
            return lava, lf
        assert fire is not None and ff is not None
        return fire, ff

    @staticmethod
    def _hue_in(hh: np.ndarray, window: tuple[float, float]) -> np.ndarray:
        lo, hi = window
        if hi - lo >= 180.0:
            return np.ones(hh.shape, bool)
        return (hh >= lo) & (hh <= hi) if lo <= hi else (hh >= lo) | (hh <= hi)

    def _lava_fire_regions(
        self,
        lava: _KindModel | None,
        fire: _KindModel | None,
        hsv: np.ndarray,
        raw: np.ndarray,
        hot: np.ndarray | None,
        x: int,
        y: int,
        reg: np.ndarray,
        h: int,
        excluded: np.ndarray | None,
        claimed: np.ndarray,
        depth: int = 0,
        keep_s: np.ndarray | None = None,
    ) -> list[HazardRegion]:
        cfg = self.cfg
        rh, rw = reg.shape
        area = int(reg.sum())
        hsv_reg = hsv[y : y + rh, x : x + rw]
        hsv_px = hsv_reg[reg]
        none = np.zeros(area, bool)
        sub_lava = lava.cand[y : y + rh, x : x + rw][reg] if lava is not None else none
        sub_fire = fire.cand[y : y + rh, x : x + rw][reg] if fire is not None else none
        fill = int(raw[y : y + rh, x : x + rw][reg].sum()) / float(rw * rh)  # before closing
        ragged_tall = fill <= cfg.fire_max_fill and rh / max(rw, 1) >= cfg.fire_min_aspect
        H, W = hsv.shape[:2]
        rr = cfg.surface_ring_small_px
        y0, y1, x0, x1 = max(0, y - rr), min(H, y + rh + rr), max(0, x - rr), min(W, x + rw + rr)
        grown = np.zeros((y1 - y0, x1 - x0), np.uint8)
        grown[y - y0 : y - y0 + rh, x - x0 : x - x0 + rw] = reg
        near = cv2.dilate(grown, np.ones((3, 3), np.uint8)) > 0
        around = cv2.dilate(grown, np.ones((2 * rr + 1, 2 * rr + 1), np.uint8)) > 0
        crop = hsv[y0:y1, x0:x1]
        # the surface the region lies on: warm pixels in and around it, so the median hue and
        # saturation see the whole texture (shroomlight, red sandstone), not only its lava-coloured texels
        surface = (around & _WARM.match(crop)) | (grown > 0)
        if keep_s is not None:
            surface &= keep_s[y0:y1, x0:x1] | (grown > 0)
        # a sub-region split off by the fallback already differs from its surroundings: its own pixels are its surface
        surface_px = crop[surface] if depth == 0 else hsv_px
        hot_frac = int((hot[y0:y1, x0:x1] & near).sum()) / float(area) if hot is not None else 0.0
        white_frac = int((_WHITE_HOT.match(crop) & near).sum()) / float(area)
        res = self._classify(lava, fire, hsv_px, sub_lava, sub_fire, area, ragged_tall, hot_frac, surface_px, white_frac)
        if res is not None and res[0].kind is HazardKind.LAVA and self._flower(hsv, x, y, reg, area):
            res = None  # a red flower's dark-orange texels inside its red petals, not a lava surface
        if res is not None and res[0].kind is HazardKind.LAVA and self._magma_base is not None:
            # a thin orange streak inside dark-red magma base texels is a magma crack, not a lava surface
            ring = around & ~(grown > 0)
            n_ring = int(ring.sum())
            if n_ring and area < n_ring and int((self._magma_base.match(crop) & ring).sum()) >= cfg.crack_base_ring * n_ring:
                res = None
        if res is not None:
            km, frac = res
            claimed[y : y + rh, x : x + rw] |= reg
            return [self._region(km.kind, km.model, x, y, reg, h, frac, excluded)]
        if depth > 0:
            return []
        # retry on the strictly matching part (a lava pool next to a near-coloured wall)
        strict = np.zeros(reg.shape, bool)
        for km in (lava, fire):
            if km is None:
                continue
            m = km.cand[y : y + rh, x : x + rw] & reg & self._hue_in(hsv_reg[..., 0], km.sig.median_h)
            if km.sig.median_s_min > 0:
                m &= hsv_reg[..., 1] >= km.sig.median_s_min
            strict |= m
        n_strict = int(strict.sum())
        if n_strict < 2 * cfg.min_area_small_px or n_strict >= area:
            return []
        closed = cv2.morphologyEx(strict.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
        out: list[HazardRegion] = []
        for j in range(1, n):
            sx, sy, sw, sh, sa = (int(v) for v in stats[j])
            if sa < 2 * cfg.min_area_small_px:
                continue
            sub = labels[sy : sy + sh, sx : sx + sw] == j
            if int((strict[sy : sy + sh, sx : sx + sw] & sub).sum()) < self.STRICT_FILL * sa:
                continue  # scattered saturated pixels inside a confuser (pumpkin ribs), not a surface
            # the sub-region must stand out from the rest of the region (lava against a duller wall),
            # not be the most saturated texels of one uniform material (red sandstone)
            full_sub = np.zeros(reg.shape, bool)
            full_sub[sy : sy + sh, sx : sx + sw] = sub
            rest = reg & ~(cv2.dilate(full_sub.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)
            if rest.sum() >= cfg.min_area_small_px:
                ds = float(np.median(hsv_reg[full_sub][:, 1])) - float(np.median(hsv_reg[rest][:, 1]))
                if ds < cfg.fallback_contrast_s:
                    continue
            out.extend(self._lava_fire_regions(lava, fire, hsv, raw, hot, x + sx, y + sy, sub, h, excluded, claimed, depth + 1, keep_s))
        return out

    STRICT_FILL = 0.6

    def _flower(self, hsv: np.ndarray, x: int, y: int, reg: np.ndarray, area: int) -> bool:
        """Red petals round a lava-coloured region (within half the region's size around it, at least the
        surface ring): at least ``FLOWER_RED_FRAC`` flower-red pixels per region pixel."""
        rh, rw = reg.shape
        k = max(self.cfg.surface_ring_small_px, (max(rh, rw) + 1) // 2)
        H, W = hsv.shape[:2]
        y0, y1, x0, x1 = max(0, y - k), min(H, y + rh + k), max(0, x - k), min(W, x + rw + k)
        grown = np.zeros((y1 - y0, x1 - x0), np.uint8)
        grown[y - y0 : y - y0 + rh, x - x0 : x - x0 + rw] = reg
        near = cv2.dilate(grown, np.ones((2 * k + 1, 2 * k + 1), np.uint8)) > 0
        return int((_FLOWER_RED.match(hsv[y0:y1, x0:x1]) & near).sum()) >= FLOWER_RED_FRAC * area

    def regions(self, bgr: np.ndarray, keep: np.ndarray | None = None) -> list[HazardRegion]:
        cfg = self.cfg
        s = max(1, cfg.scale)
        small = _subsample(bgr, s)
        h, w = small.shape[:2]
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        keep_s = None
        excluded = None
        if keep is not None:
            keep_s = _subsample(keep, s)[:h, :w] > 0
            excluded = ~keep_s
        kinds: dict[str, _KindModel] = {}
        for name, kind in ((LAVA, HazardKind.LAVA), (FIRE, HazardKind.FIRE), (MAGMA, HazardKind.MAGMA)):
            model = self.book.get(name)
            sig = self.signature(name)
            if model is None or sig is None:
                continue
            cand = _model_mask(model, small, hsv)
            if keep_s is not None:
                cand &= keep_s
            kinds[name] = _KindModel(kind, model, sig, cand)
        if not kinds:
            return []
        lava, fire, magma = kinds.get(LAVA), kinds.get(FIRE), kinds.get(MAGMA)
        self._magma_base = magma.sig.base if magma is not None else None
        out: list[HazardRegion] = []
        claimed = np.zeros((h, w), bool)
        k3 = np.ones((3, 3), np.uint8)
        raw = np.zeros((h, w), bool)
        for km in (lava, fire):
            if km is not None:
                raw |= km.cand
        if raw.any():
            hot = _hot(hsv) if fire is not None else None
            union = cv2.morphologyEx(raw.astype(np.uint8), cv2.MORPH_CLOSE, k3)
            n, labels, stats, _ = cv2.connectedComponentsWithStats(union, connectivity=8)
            for i in range(1, n):
                x, y, rw, rh, area = (int(v) for v in stats[i])
                if area < cfg.min_area_small_px:
                    continue
                reg = labels[y : y + rh, x : x + rw] == i
                out.extend(self._lava_fire_regions(lava, fire, hsv, raw, hot, x, y, reg, h, excluded, claimed, 0, keep_s))
        if magma is not None:
            cand = magma.cand & ~(cv2.dilate(claimed.astype(np.uint8), k3, iterations=2) > 0)
            if cand.any():
                closed = cv2.morphologyEx(cand.astype(np.uint8), cv2.MORPH_CLOSE, k3)
                n, labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
                for i in range(1, n):
                    x, y, rw, rh, area = (int(v) for v in stats[i])
                    if area < cfg.min_area_small_px:
                        continue
                    reg = labels[y : y + rh, x : x + rw] == i
                    hsv_px = hsv[y : y + rh, x : x + rw][reg]
                    frac = self._magma_passes(magma.sig, hsv_px, int(reg.sum()), cand[y : y + rh, x : x + rw][reg])
                    if frac is not None:
                        out.append(self._region(HazardKind.MAGMA, magma.model, x, y, reg, h, frac, excluded))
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
    """Small lava-coloured specks (lava pop and drip particles) away from lava surfaces.

    Works on every ``particle_scale``-th pixel (subsampling, not area averaging, which would
    dilute a 3-pixel speck below the colour test). Speck pixels are saturated orange: the
    lava signature's hue window, ``particle_min_s`` and at least ``particle_min_v`` (drip
    particles render at full brightness, brighter than a lava surface can). Components
    larger than ``particle_max_area_small_px`` are surfaces; specks within
    ``particle_exclusion_px`` of them are their fringe and are dropped. A speck with bright
    yellow / white flame pixels around it (within ``particle_flame_radius`` x its size) is a
    torch, lantern or fire tip, not a particle. Other small orange sprites can still match,
    which is why the observations carry low confidence and no distance.
    """

    def __init__(self, book: ColourBook, config: HazardConfig | None = None) -> None:
        self.book = book
        self.cfg = config or HazardConfig()
        self._cls: PixelClass | None | bool = False

    @property
    def available(self) -> bool:
        return LAVA in self.book or FIRE in self.book

    def speck_class(self) -> PixelClass | None:
        if self._cls is False:
            sig = signature_for(LAVA, self.book.get(LAVA)) or signature_for(FIRE, self.book.get(FIRE))
            if sig is None:
                self._cls = None
            else:
                self._cls = PixelClass(
                    h=(float(self.cfg.particle_h[0]), float(self.cfg.particle_h[1])),
                    s=(float(self.cfg.particle_min_s), 255.0),
                    v=(float(self.cfg.particle_min_v), 255.0),
                )
        return self._cls  # type: ignore[return-value]

    def specks(self, bgr: np.ndarray, keep: np.ndarray | None = None) -> list[HazardRegion]:
        cfg = self.cfg
        cls = self.speck_class()
        if cls is None:
            return []
        s = max(1, cfg.particle_scale)
        small = np.ascontiguousarray(bgr[::s, ::s])
        h, w = small.shape[:2]
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        m = cls.match(hsv).astype(np.uint8) * 255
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
        models = [mm for mm in (self.book.get(LAVA), self.book.get(FIRE)) if mm is not None]
        base = max((mm.confidence_scale for mm in models), default=0.5)
        conf = max(0.05, min(0.6, base * cfg.particle_confidence))
        out: list[HazardRegion] = []
        for i in range(1, n):
            x, y, rw, rh, area = (int(v) for v in stats[i])
            if area > cfg.particle_max_area_small_px:
                continue
            if large[y : y + rh, x : x + rw].any():
                continue
            # neighbourhood at FULL resolution (a far torch's white texel can fall between samples)
            r = (int(math.ceil(cfg.particle_flame_radius * max(rw, rh))) + 1) * s
            fy0, fy1 = max(0, y * s - r), min(bgr.shape[0], (y + rh) * s + r)
            fx0, fx1 = max(0, x * s - r), min(bgr.shape[1], (x + rw) * s + r)
            nb = cv2.cvtColor(np.ascontiguousarray(bgr[fy0:fy1, fx0:fx1]), cv2.COLOR_BGR2HSV)
            own = cls.match(nb)
            if int(own.sum()) < cfg.particle_min_px:
                continue  # a lone orange pixel (a far torch whose flame is hidden), too small to be a particle
            near = (_SPECK_NEIGHBOURS[0].match(nb) | _SPECK_NEIGHBOURS[1].match(nb)) & ~own
            if keep is not None:
                near &= keep[fy0:fy1, fx0:fx1] > 0
            if near.any():
                continue  # a torch / lantern flame, a fire tip or a flower, not a particle
            if int(_FLOWER_RED.match(nb).sum()) >= cfg.particle_min_px:
                continue  # red petals round it (a poppy, a tulip, a rose bush): a flower texel, not a drip
            k = 2 * max(2, s) + 1
            ring = (cv2.dilate(own.astype(np.uint8), np.ones((k, k), np.uint8)) > 0) & ~own
            if (_SPECK_SURFACE.match(nb) & ring).sum() >= cfg.particle_surface_frac * max(1, int(ring.sum())):
                continue  # a texel of an orange surface (shroomlight, terracotta, wool), not a particle in the air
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
