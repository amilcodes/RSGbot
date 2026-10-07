"""Colour models for classical scene detection (lava, fire, structure materials, eye sprite).

Two model kinds, both producing a binary mask from a BGR image (palette models through a
lazily built 32x32x32 lookup table over 5-bit RGB bins, so a mask costs one table read per
pixel):

:class:`PaletteModel`
    Reference colours (RGB) plus a brightness-scale range. A pixel ``p`` matches reference
    ``c`` when ``|p - s c| <= tol`` for the best scale ``s`` clamped to
    ``[scale_lo, scale_hi]``: block lighting multiplies texture colours, so matching is
    invariant to the light level inside that range. Palettes are extracted at run time
    from the user's 1.16.1 jar textures (:meth:`ColourBook.from_assets`, k-means over
    the opaque texels), or loaded from machine calibration. No Mojang colours are vendored.

:class:`HsvRangeModel`
    An HSV box (OpenCV units: H 0..180, S and V 0..255; ``h_lo > h_hi`` wraps through
    red). Used for calibration mappings (``kind: hsv``) and the hue-only uncalibrated
    defaults in :meth:`ColourBook.defaults` (warped, eye sprite, particles), which are
    detector tuning parameters (not game facts) and carry a confidence scale below 1 so
    downstream code knows they are uncalibrated.

:class:`SignatureModel` (lava, fire, magma)
    The emissive hazards are recognised by a :class:`HazardSignature`: per-pixel HSV classes
    measured from the jar textures (lava's orange-yellow still texture, fire's deep-orange
    flame texels, magma's dark-red base and bright cracks) under the face-shading range
    the renderer can apply, plus REGION rules (median hue / saturation, class fractions,
    base / crack mix). Real 1.16.1 confusers fail them: orange terracotta and red
    sandstone (saturation too low), oak planks and doors (hue and saturation), hay bales
    and pumpkins (hue), torches and shroomlight (brighter than lava or fire can render,
    and too yellow), the scene seen through the translucent F3 boxes (desaturated).
    Without the jar, :meth:`HazardSignature.default` gives the same rules from the
    recorded vanilla texture statistics; a palette model (machine calibration, tests)
    gets a signature derived from its own colours.

Known limits (documented in docs/modules/perception_detector.md): distance fog in the
Nether blends far blocks toward the fog colour, so colour-mass detection is a near/mid
range cue; biome tint and gamma settings shift colours (calibration keys include gamma).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, ClassVar, Mapping, Protocol, runtime_checkable

import cv2
import numpy as np

# Names used across the vision package.
LAVA = "lava"
FIRE = "fire"
MAGMA = "magma"
BLACKSTONE = "blackstone"  # BASTION blackstone (polished / bricks / gilded), not natural blackstone
BASALT = "basalt"
NETHER_BRICKS = "nether_bricks"
WARPED = "warped"
EYE_SPRITE = "eye_sprite"
PURPLE_PARTICLES = "purple_particles"
OBSIDIAN = "obsidian"
IRON_BARS = "iron_bars"
VOID = "void"

TEXTURE_SOURCES: dict[str, tuple[str, ...]] = {
    LAVA: ("lava_still",),
    FIRE: ("fire_0", "fire_1"),
    MAGMA: ("magma",),
    # Bastion-specific textures only: natural blackstone is a main block of the basalt
    # deltas (an avoid biome), so it must not feed the bastion cue.
    BLACKSTONE: (
        "polished_blackstone_bricks",
        "cracked_polished_blackstone_bricks",
        "chiseled_polished_blackstone",
        "gilded_blackstone",
        "polished_blackstone",
    ),
    BASALT: ("basalt_side", "basalt_top"),
    NETHER_BRICKS: ("nether_bricks",),
    WARPED: ("warped_wart_block", "warped_nylium", "warped_stem"),
    EYE_SPRITE: ("ender_eye",),
    OBSIDIAN: ("obsidian",),
    IRON_BARS: ("iron_bars",),
}
"""Jar texture names (block or item textures) a palette is extracted from, per model name."""

EMISSIVE = frozenset({LAVA, FIRE, MAGMA})
"""Light-emitting textures render near full brightness, so their scale range is narrow."""


@runtime_checkable
class ColourModel(Protocol):
    name: str
    confidence_scale: float
    calibrated: bool

    def mask(self, bgr: np.ndarray) -> np.ndarray:
        """uint8 mask (255 = match) of the same height and width as ``bgr``."""
        ...


@dataclass(frozen=True)
class PaletteModel:
    name: str
    colours_rgb: tuple[tuple[int, int, int], ...]
    scale_lo: float = 0.3
    scale_hi: float = 1.15
    tol: float = 20.0
    confidence_scale: float = 1.0
    calibrated: bool = True

    def __post_init__(self) -> None:
        if not self.colours_rgb:
            raise ValueError(f"palette model {self.name!r} needs at least one colour")
        if not 0 < self.scale_lo <= self.scale_hi:
            raise ValueError("need 0 < scale_lo <= scale_hi")

    def matches_rgb(self, rgb: np.ndarray) -> np.ndarray:
        """Exact palette test for an (N, 3) float RGB array -> (N,) bool."""
        p = rgb.astype(np.float32)
        c = np.asarray(self.colours_rgb, dtype=np.float32)  # K x 3
        cc = np.maximum((c * c).sum(axis=1), 1e-6)  # K
        dot = p @ c.T  # N x K
        s = np.clip(dot / cc, self.scale_lo, self.scale_hi)
        pp = (p * p).sum(axis=1, keepdims=True)
        resid2 = pp - 2.0 * s * dot + (s * s) * cc
        return resid2.min(axis=1) <= self.tol * self.tol

    @cached_property
    def _lut(self) -> np.ndarray:
        """Match table over 5-bit-per-channel RGB bins (evaluated at bin centres)."""
        q = (np.arange(32, dtype=np.float32) * 8.0 + 3.5)
        r, g, b = np.meshgrid(q, q, q, indexing="ij")
        rgb = np.stack([r.ravel(), g.ravel(), b.ravel()], axis=1)
        return (self.matches_rgb(rgb).astype(np.uint8) * 255).reshape(-1)

    def mask(self, bgr: np.ndarray) -> np.ndarray:
        b = bgr[..., 0] >> 3
        g = bgr[..., 1] >> 3
        r = bgr[..., 2] >> 3
        idx = (r.astype(np.int32) << 10) | (g.astype(np.int32) << 5) | b.astype(np.int32)
        return self._lut[idx]

    @classmethod
    def from_texture(
        cls,
        name: str,
        rgba: np.ndarray,
        *,
        k: int = 6,
        emissive: bool = False,
        tol: float = 20.0,
        min_alpha: int = 128,
    ) -> "PaletteModel":
        """k-means palette of a texture's opaque texels (deterministic)."""
        if rgba.ndim != 3 or rgba.shape[2] < 3:
            raise ValueError("texture must be HxWx3 or HxWx4")
        px = rgba.reshape(-1, rgba.shape[2])
        if rgba.shape[2] == 4:
            px = px[px[:, 3] >= min_alpha]
        rgb = px[:, :3].astype(np.float32)
        if rgb.shape[0] == 0:
            raise ValueError(f"texture for {name!r} has no opaque texels")
        uniq = np.unique(rgb, axis=0)
        kk = int(min(k, uniq.shape[0]))
        if kk == uniq.shape[0]:
            centres = uniq
        else:
            cv2.setRNGSeed(1234)
            crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.5)
            _, _, centres = cv2.kmeans(rgb, kk, None, crit, 4, cv2.KMEANS_PP_CENTERS)
        cols = tuple(tuple(int(round(float(v))) for v in row) for row in centres)
        lo, hi = (0.8, 1.2) if emissive else (0.3, 1.15)
        return cls(name=name, colours_rgb=cols, scale_lo=lo, scale_hi=hi, tol=tol)  # type: ignore[arg-type]


# --- hazard signatures ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class PixelClass:
    """An HSV box (OpenCV units). ``h[0] > h[1]`` wraps through red."""

    h: tuple[float, float]
    s: tuple[float, float] = (0.0, 255.0)
    v: tuple[float, float] = (0.0, 255.0)

    def match(self, hsv: np.ndarray) -> np.ndarray:
        """bool mask over an (..., 3) uint8 HSV array."""
        hh = hsv[..., 0]
        ss = hsv[..., 1]
        vv = hsv[..., 2]
        h0, h1 = self.h
        hue = (hh >= h0) & (hh <= h1) if h0 <= h1 else (hh >= h0) | (hh <= h1)
        return hue & (ss >= self.s[0]) & (ss <= self.s[1]) & (vv >= self.v[0]) & (vv <= self.v[1])


def _hsv_of_rgb(rgb: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(np.asarray(rgb, dtype=np.uint8).reshape(1, -1, 3), cv2.COLOR_RGB2HSV)[0].astype(np.float32)


def _hue_range(lo: float, hi: float) -> tuple[float, float]:
    """Normalise a hue window to 0..180 (``lo > hi`` afterwards means it wraps through red)."""
    if hi - lo >= 180.0:
        return (0.0, 180.0)
    return (lo % 180.0, hi % 180.0 if hi > 180.0 else hi)


def _circular_hue_window(h: np.ndarray, lo_pct: float, hi_pct: float) -> tuple[float, float]:
    """Hue percentiles on the OpenCV circle (0..180), rotated so red hues do not split."""
    shifted = (h + 90.0) % 180.0  # red (0 / 180) -> 90: the textures here are red-orange-yellow
    lo, hi = np.percentile(shifted, [lo_pct, hi_pct])
    return float((lo - 90.0) % 180.0), float((hi - 90.0) % 180.0)


@dataclass(frozen=True)
class HazardSignature:
    """How a lava / fire / magma surface looks on screen: pixel classes plus region rules.

    ``pixel``: the class whose pixels make candidate regions (lava texels; fire's
    deep-orange flame texels; magma's bright cracks). ``base`` (magma only): the dark-red
    base texels; a magma region needs both, finely mixed. Region rules: the median hue of
    the class pixels within ``median_h`` and their median saturation at least
    ``median_s_min``; at least ``min_fraction`` of the region's pixels in the class (in
    ``base`` U ``pixel`` for magma, with ``base_fraction`` / ``crack_fraction`` bounds).
    """

    kind: str
    pixel: PixelClass
    median_h: tuple[float, float] = (0.0, 180.0)
    median_s_min: float = 0.0
    min_fraction: float = 0.5
    base: PixelClass | None = None
    base_fraction: float = 0.0
    crack_fraction: tuple[float, float] = (0.0, 1.0)
    white_min: float = 0.0  # white-hot pixels (in / around the region) per region pixel needed (fire's flame core)
    surface_stats: bool = False  # medians over the whole surface around the region (lava), not only the class pixels
    source: str = "default"

    # shading the renderer applies to an emissive surface: face shade 0.5 (bottom) .. 1.0 (top),
    # a little headroom for capture rounding
    SHADE: ClassVar[tuple[float, float]] = (0.55, 1.03)
    FIRE_SHADE: ClassVar[tuple[float, float]] = (0.85, 1.03)  # fire models are unshaded ("shade": false)

    @classmethod
    def from_rgb(cls, kind: str, rgb: np.ndarray, *, source: str, shade: tuple[float, float] | None = None) -> "HazardSignature":
        """Signature from texture texels (or palette colours) of ``kind``: (N, 3) uint8 RGB."""
        rgb = np.asarray(rgb, dtype=np.uint8).reshape(-1, 3)
        if rgb.shape[0] == 0:
            raise ValueError(f"no texels for {kind!r}")
        lo_sh, hi_sh = shade or cls.SHADE
        hsv = _hsv_of_rgb(rgb)
        small = rgb.shape[0] < 32  # a palette: use the extremes, not percentiles
        plo, phi = (0.0, 100.0) if small else (1.0, 99.0)
        if kind == MAGMA:
            dark = hsv[:, 2] < 150
            bright = ~dark
            if dark.sum() >= 4 and bright.sum() >= 4 and not small:
                b, c = hsv[dark], hsv[bright]
                bh = _circular_hue_window(b[:, 0], plo, phi)
                base = PixelClass(
                    h=_hue_range(bh[0] - 2.0, bh[1] + 2.0 + (180.0 if bh[0] > bh[1] else 0.0)),
                    s=(float(np.percentile(b[:, 1], plo)) - 14.0, float(np.percentile(b[:, 1], phi)) + 16.0),
                    v=(float(np.percentile(b[:, 2], plo)) * 0.5, float(np.percentile(b[:, 2], phi)) * hi_sh),
                )
                ch = _circular_hue_window(c[:, 0], plo, phi)
                crack = PixelClass(
                    h=_hue_range(ch[0] - 1.5, ch[1] + 1.5),
                    s=(float(np.percentile(c[:, 1], plo)) - 12.0, 255.0),
                    v=(float(np.percentile(c[:, 2], plo)) * lo_sh, 255.0),
                )
                frac = float(bright.mean())
                return cls(
                    kind=kind,
                    pixel=crack,
                    base=base,
                    median_h=_hue_range(ch[0] - 1.5, ch[1] + 1.5),
                    min_fraction=0.6,
                    base_fraction=max(0.2, 0.5 * float(dark.mean())),
                    crack_fraction=(max(0.04, 0.2 * frac), min(0.75, 2.0 * frac)),
                    source=source,
                )
        white_min = 0.0
        if kind == FIRE:
            if shade is None:
                lo_sh, hi_sh = cls.FIRE_SHADE
            if not small:
                white = float(((hsv[:, 1] <= 70) & (hsv[:, 2] >= 225)).mean())
                white_min = min(0.03, 0.25 * white)  # flames carry their white-hot core (13 % of fire_0 texels)
                core = hsv[hsv[:, 1] >= 200]  # the deep-orange flame texels (the white-hot core is not used)
                if core.shape[0] >= 16:
                    hsv = core
        hw = _circular_hue_window(hsv[:, 0], plo, phi)
        hmed = float(np.median(hsv[:, 0]))
        smed = float(np.median(hsv[:, 1]))
        s_hi = 255.0 if (small or kind != LAVA) else min(255.0, float(np.percentile(hsv[:, 1], phi)) + 4.0)  # orange concrete is S 255
        pixel = PixelClass(
            h=_hue_range(hw[0] - 1.5, hw[1] + 1.5 + (180.0 if hw[0] > hw[1] else 0.0)),
            s=(float(np.percentile(hsv[:, 1], plo)) - 10.0, s_hi),
            v=(float(np.percentile(hsv[:, 2], plo)) * lo_sh, min(255.0, float(np.percentile(hsv[:, 2], phi)) * hi_sh)),
        )
        if small:
            med_h = pixel.h
            med_s = pixel.s[0]
        elif kind == LAVA:
            med_h = (hmed - 3.0, hmed + 1.5)  # per-frame medians 10-12; orange wool / concrete / red sandstone sit at 13
            med_s = smed - 16.0
        else:
            med_h = (hmed - 2.5, hmed + 3.0)
            med_s = smed - 16.0
        return cls(
            kind=kind, pixel=pixel, median_h=med_h, median_s_min=med_s, min_fraction=0.5, white_min=white_min, surface_stats=kind == LAVA and not small, source=source
        )

    @classmethod
    def from_texture(cls, kind: str, rgba: np.ndarray, *, source: str = "jar", min_alpha: int = 128) -> "HazardSignature":
        px = np.asarray(rgba).reshape(-1, np.asarray(rgba).shape[-1])
        if px.shape[1] == 4:
            px = px[px[:, 3] >= min_alpha]
        return cls.from_rgb(kind, px[:, :3], source=source)

    @classmethod
    def default(cls, kind: str) -> "HazardSignature":
        """Rules from the recorded statistics of the vanilla 1.16.1 textures (no jar needed).

        lava_still: H 8-18 (median 11), S 187-246 (median 238), V 202-233; fire_0/1 flame
        texels (S >= 200): H 11-22 (median 15), V 177-230; magma: base H 0, S 143-169,
        V 65-114 (62 %), cracks H 11-15, S 165-247, V 202-251 (38 %). These are tuning
        defaults (``source='default'``); the jar textures replace them when configured.
        """
        lo, hi = cls.SHADE
        if kind == LAVA:
            return cls(
                LAVA, PixelClass(h=(6.5, 19.5), s=(177.0, 251.0), v=(202 * lo, 240.0)), median_h=(8.0, 12.5), median_s_min=222.0, surface_stats=True, source="default"
            )
        if kind == FIRE:
            return cls(
                FIRE, PixelClass(h=(9.5, 23.5), s=(190.0, 255.0), v=(177 * cls.FIRE_SHADE[0], 237.0)), median_h=(12.5, 18.0), median_s_min=232.0, white_min=0.03, source="default"
            )
        if kind == MAGMA:
            return cls(
                MAGMA,
                PixelClass(h=(9.5, 16.5), s=(153.0, 255.0), v=(202 * lo, 255.0)),
                median_h=(9.5, 16.5),
                min_fraction=0.6,
                base=PixelClass(h=(178.0, 2.0), s=(129.0, 185.0), v=(32.0, 118.0)),
                base_fraction=0.31,
                crack_fraction=(0.075, 0.75),
                source="default",
            )
        raise ValueError(f"no default signature for {kind!r}")

    @classmethod
    def from_hsv_box(cls, kind: str, h: tuple[int, int], s: tuple[int, int], v: tuple[int, int], source: str = "hsv") -> "HazardSignature":
        """A plain HSV box (uncalibrated / calibration mapping): pixel class only, no extra region rules."""
        return cls(kind, PixelClass(h=(float(h[0]), float(h[1])), s=(float(s[0]), float(s[1])), v=(float(v[0]), float(v[1]))), source=source)

    def match(self, hsv: np.ndarray) -> np.ndarray:
        """Candidate pixels: the class (and the magma base)."""
        m = self.pixel.match(hsv)
        if self.base is not None:
            m = m | self.base.match(hsv)
        return m


@dataclass(frozen=True)
class SignatureModel:
    """A ColourModel whose mask is a :class:`HazardSignature`'s candidate pixels."""

    name: str
    signature: HazardSignature
    confidence_scale: float = 1.0
    calibrated: bool = True

    def mask_hsv(self, hsv: np.ndarray) -> np.ndarray:
        return self.signature.match(hsv).astype(np.uint8) * 255

    def mask(self, bgr: np.ndarray) -> np.ndarray:
        return self.mask_hsv(cv2.cvtColor(np.ascontiguousarray(bgr), cv2.COLOR_BGR2HSV))


def signature_for(name: str, model: Any) -> HazardSignature | None:
    """The hazard signature of a book model (derived from its colours when it is not a SignatureModel)."""
    if model is None:
        return None
    sig = getattr(model, "signature", None)
    if isinstance(sig, HazardSignature):
        return sig
    if isinstance(model, PaletteModel):
        return HazardSignature.from_rgb(name, np.asarray(model.colours_rgb), source=f"palette:{name}", shade=(model.scale_lo, model.scale_hi))
    if isinstance(model, HsvRangeModel):
        return HazardSignature.from_hsv_box(name, model.h, model.s, model.v)
    return None


@dataclass(frozen=True)
class HsvRangeModel:
    name: str
    h: tuple[int, int]  # OpenCV hue 0..180; lo > hi wraps
    s: tuple[int, int] = (0, 255)
    v: tuple[int, int] = (0, 255)
    confidence_scale: float = 0.7
    calibrated: bool = False

    def mask(self, bgr: np.ndarray) -> np.ndarray:
        hsv = cv2.cvtColor(np.ascontiguousarray(bgr), cv2.COLOR_BGR2HSV)
        (hl, hh), (sl, sh), (vl, vh) = self.h, self.s, self.v
        if hl <= hh:
            return cv2.inRange(hsv, (hl, sl, vl), (hh, sh, vh))
        a = cv2.inRange(hsv, (hl, sl, vl), (180, sh, vh))
        b = cv2.inRange(hsv, (0, sl, vl), (hh, sh, vh))
        return cv2.bitwise_or(a, b)


def model_from_mapping(name: str, d: Mapping[str, Any]) -> ColourModel:
    """Build a model from a calibration mapping (``kind: palette | hsv``)."""
    kind = d.get("kind")
    if kind == "palette":
        cols = tuple(tuple(int(x) for x in c) for c in d["colours_rgb"])
        sc = d.get("scale", (0.3, 1.15))
        return PaletteModel(
            name=name,
            colours_rgb=cols,  # type: ignore[arg-type]
            scale_lo=float(sc[0]),
            scale_hi=float(sc[1]),
            tol=float(d.get("tol", 20.0)),
            confidence_scale=float(d.get("confidence_scale", 1.0)),
            calibrated=bool(d.get("calibrated", True)),
        )
    if kind == "hsv":
        return HsvRangeModel(
            name=name,
            h=tuple(int(x) for x in d["h"]),  # type: ignore[arg-type]
            s=tuple(int(x) for x in d.get("s", (0, 255))),  # type: ignore[arg-type]
            v=tuple(int(x) for x in d.get("v", (0, 255))),  # type: ignore[arg-type]
            confidence_scale=float(d.get("confidence_scale", 0.7)),
            calibrated=bool(d.get("calibrated", False)),
        )
    raise ValueError(f"colour model {name!r}: kind must be 'palette' or 'hsv', got {kind!r}")


@dataclass
class ColourBook:
    """Named colour models. Missing names mean "this cue is not available" (never a guess)."""

    models: dict[str, ColourModel] = field(default_factory=dict)
    source: str = "empty"

    def get(self, name: str) -> ColourModel | None:
        return self.models.get(name)

    def __contains__(self, name: str) -> bool:
        return name in self.models

    def names(self) -> list[str]:
        return sorted(self.models)

    def merged(self, other: "ColourBook") -> "ColourBook":
        """``other`` wins on name clashes."""
        return ColourBook({**self.models, **other.models}, source=f"{self.source}+{other.source}")

    @classmethod
    def defaults(cls) -> "ColourBook":
        """Uncalibrated tuning defaults for the cues that are distinctive by hue alone.

        Lava and fire use :meth:`HazardSignature.default` (the recorded vanilla texture
        statistics); magma needs the jar texture (its dark base is close to netherrack).

        Structure materials (blackstone, nether bricks, basalt), obsidian, iron bars and the void
        are dark, low-saturation colours that hue ranges cannot separate from shadows, so
        they are NOT in the defaults: they need jar palettes or machine calibration.
        """
        m: dict[str, ColourModel] = {
            LAVA: SignatureModel(LAVA, HazardSignature.default(LAVA), confidence_scale=0.7, calibrated=False),
            FIRE: SignatureModel(FIRE, HazardSignature.default(FIRE), confidence_scale=0.6, calibrated=False),
            WARPED: HsvRangeModel(WARPED, h=(80, 100), s=(100, 255), v=(50, 255), confidence_scale=0.5),
            EYE_SPRITE: HsvRangeModel(EYE_SPRITE, h=(60, 95), s=(90, 255), v=(60, 255), confidence_scale=0.6),
            PURPLE_PARTICLES: HsvRangeModel(PURPLE_PARTICLES, h=(125, 160), s=(80, 255), v=(80, 255), confidence_scale=0.6),
        }
        return cls(m, source="defaults")

    @classmethod
    def from_assets(cls, assets: Any, *, k: int = 6, tol: float = 20.0) -> "ColourBook":
        """Palettes from the jar's block/item textures via an AssetSource (``item_texture``).

        Lava, fire and magma get :class:`SignatureModel` s measured from their (animated)
        textures; the other names get k-means palettes.

        Names whose textures are absent are skipped. Particle colours are tinted at run
        time and have no texture, so ``purple_particles`` stays with defaults/calibration.
        """
        m: dict[str, ColourModel] = {}
        for name, textures in TEXTURE_SOURCES.items():
            stacks: list[np.ndarray] = []
            for t in textures:
                tex = assets.item_texture(t)
                if tex is None:
                    continue
                arr = np.asarray(tex)
                if arr.ndim == 3 and arr.shape[2] in (3, 4):
                    stacks.append(arr.reshape(-1, 1, arr.shape[2]))
            if not stacks:
                continue
            width = max(s.shape[2] for s in stacks)
            stacks = [s if s.shape[2] == width else np.concatenate([s, np.full(s.shape[:2] + (1,), 255, np.uint8)], axis=2) for s in stacks]
            tex_all = np.concatenate(stacks, axis=0)
            try:
                if name in EMISSIVE:
                    m[name] = SignatureModel(name, HazardSignature.from_texture(name, tex_all, source=f"jar:{'+'.join(textures)}"))
                else:
                    m[name] = PaletteModel.from_texture(name, tex_all, k=k, emissive=False, tol=tol)
            except ValueError:
                continue
        describe = getattr(assets, "describe", lambda: "assets")()
        return cls(m, source=f"assets:{describe}")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Mapping[str, Any]], source: str = "calibration") -> "ColourBook":
        return cls({name: model_from_mapping(name, d) for name, d in data.items()}, source=source)
