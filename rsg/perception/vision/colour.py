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
    red). Used for the uncalibrated defaults in :meth:`ColourBook.defaults`, which are
    detector tuning parameters (not game facts) and carry a confidence scale below 1 so
    downstream code knows they are uncalibrated.

Known limits (documented in docs/modules/perception_detector.md): distance fog in the
Nether blends far blocks toward the fog colour, so colour-mass detection is a near/mid
range cue; biome tint and gamma settings shift colours (calibration keys include gamma).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Mapping, Protocol, runtime_checkable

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
        """Uncalibrated HSV tuning defaults for the cues that are distinctive by hue alone.

        Structure materials (blackstone, nether bricks, basalt), obsidian, iron bars and the void
        are dark, low-saturation colours that hue ranges cannot separate from shadows, so
        they are NOT in the defaults: they need jar palettes or machine calibration.
        """
        m: dict[str, ColourModel] = {
            LAVA: HsvRangeModel(LAVA, h=(4, 26), s=(140, 255), v=(140, 255), confidence_scale=0.7),
            FIRE: HsvRangeModel(FIRE, h=(6, 32), s=(90, 255), v=(170, 255), confidence_scale=0.6),
            WARPED: HsvRangeModel(WARPED, h=(80, 100), s=(100, 255), v=(50, 255), confidence_scale=0.5),
            EYE_SPRITE: HsvRangeModel(EYE_SPRITE, h=(60, 95), s=(90, 255), v=(60, 255), confidence_scale=0.6),
            PURPLE_PARTICLES: HsvRangeModel(PURPLE_PARTICLES, h=(125, 160), s=(80, 255), v=(80, 255), confidence_scale=0.6),
        }
        return cls(m, source="defaults")

    @classmethod
    def from_assets(cls, assets: Any, *, k: int = 6, tol: float = 20.0) -> "ColourBook":
        """Palettes from the jar's block/item textures via an AssetSource (``item_texture``).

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
                m[name] = PaletteModel.from_texture(name, tex_all, k=k, emissive=name in EMISSIVE, tol=tol)
            except ValueError:
                continue
        describe = getattr(assets, "describe", lambda: "assets")()
        return cls(m, source=f"assets:{describe}")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Mapping[str, Any]], source: str = "calibration") -> "ColourBook":
        return cls({name: model_from_mapping(name, d) for name, d in data.items()}, source=source)
