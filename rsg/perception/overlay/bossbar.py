"""Boss bar -> :class:`rsg.core.observation.BossBar` (channel BOSSBAR); the dragon's HP.

The 1.16.1 boss bar is a textured strip at the top centre: the empty texture across the
full width, then the progress texture over the first ``int(fraction * 183)`` units
(clipped to the 182-unit width), with the boss name centred above it (white, shadow).

The filled width is found per GUI column:

* with reference colours (calibration, or the jar's ``gui/bars.png`` strips) each
  column is classified as progress or background, and the colour is identified;
* without references, a two-segment fit on luminance finds the edge (the progress
  texture is brighter than the background). A uniform bar is then ambiguous (full or
  empty) and reads as UNKNOWN rather than a guess.

The fraction resolution is one column (about 0.55 %, about 1.1 dragon HP);
:func:`dragon_hp` converts with ``dragon.health`` from the fact base.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from rsg.core.assets import AssetSource
from rsg.core.knowledge import FactBase
from rsg.core.observation import BossBar, Frame, ObsChannel, Reading
from rsg.core.stamp import Stamp

from ..calibration.layout import BossBarLayout
from ..text.decode import segments
from ..text.ink import InkMode, InkSpec, sample_grid, scaled_size
from ..text.lexicon import LangLexicon
from ..text.reader import LineRead, TextReader
from .base import OverlayContext, OverlaySource

BAR_COLOURS: tuple[str, ...] = ("pink", "blue", "red", "green", "yellow", "purple", "white")
"""Boss-bar colours in the row order of ``gui/bars.png`` (two 5-px strips per colour)."""

DRAGON_NAME_KEY = "entity.minecraft.ender_dragon"
DRAGON_BAR_COLOUR = "pink"
"""Presentation style of the dragon's bar (one of BAR_COLOURS); checked only when a colour was identified."""

RGBf = tuple[float, float, float]


def bar_reference_colours(assets: AssetSource, layout: BossBarLayout | None = None) -> dict[str, tuple[RGBf, RGBf]] | None:
    """``{colour: (progress_rgb, background_rgb)}`` from the jar's bar texture, or None."""
    lay = layout or BossBarLayout()
    tex = assets.gui_texture("bars")
    if tex is None:
        return None
    out: dict[str, tuple[RGBf, RGBf]] = {}
    hgt = lay.bar_height
    for i, name in enumerate(BAR_COLOURS):
        bg = tex[i * 2 * hgt : i * 2 * hgt + hgt, : lay.bar_width]
        pr = tex[i * 2 * hgt + hgt : (i + 1) * 2 * hgt, : lay.bar_width]
        if bg.size == 0 or pr.size == 0:
            continue

        def mean(a: np.ndarray) -> RGBf:
            m = a[..., 3] > 0
            if not m.any():
                return (0.0, 0.0, 0.0)
            v = a[..., :3][m].mean(axis=0)
            return (float(v[0]), float(v[1]), float(v[2]))

        out[name] = (mean(pr), mean(bg))
    return out or None


@dataclass(frozen=True)
class BossBarRead:
    name: LineRead | None
    filled: int | None  # filled columns (GUI units)
    fraction: float | None
    colour: str | None
    confidence: float
    detail: str = ""


def _luma(rgb: np.ndarray) -> np.ndarray:
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


class BossBarReader:
    def __init__(self, reader: TextReader, layout: BossBarLayout, references: dict[str, tuple[RGBf, RGBf]] | None = None) -> None:
        self.reader = reader
        self.layout = layout
        self.references = references or {}

    def column_colours(self, pixels: np.ndarray, scale: int, index: int = 0) -> np.ndarray | None:
        """Mean RGB per bar column (bar_width, 3), or None when the bar is off-frame."""
        lay = self.layout
        h, w = pixels.shape[:2]
        sw, _ = scaled_size(w, h, scale)
        x0 = sw // 2 - lay.bar_width // 2
        y0 = lay.bar_top + index * lay.pitch
        if x0 < 0 or (y0 + lay.bar_height) * scale > h or (x0 + lay.bar_width) * scale > w:
            return None
        reg = pixels[y0 * scale : (y0 + lay.bar_height) * scale, x0 * scale : (x0 + lay.bar_width) * scale].astype(np.float32)
        cols = reg.reshape(lay.bar_height * scale, lay.bar_width, scale, 3).mean(axis=(0, 2))
        return cols[:, ::-1]  # BGR -> RGB

    def read_name(self, pixels: np.ndarray, scale: int, index: int = 0) -> LineRead | None:
        lay = self.layout
        h, w = pixels.shape[:2]
        sw, _ = scaled_size(w, h, scale)
        top = lay.name_top + index * lay.pitch
        spec = InkSpec(mode=InkMode.MIN, threshold=lay.name_ink_threshold)
        sample = sample_grid(pixels, 0, top * scale, sw, scale, spec)
        dec = self.reader.decoder(None)
        for s0, e0 in segments(sample.codes, 3 * dec.space_advance + 1):
            line = self.reader.decode_span(sample, max(0, s0 - dec.max_leading_blank), min(sw, e0 + dec.max_advance), mode=spec.mode, approximate=False, stats=False)
            if line.text is None or not line.exact:
                continue
            width = self.reader.font.text_width(line.text)
            if abs(line.start_col - (sw // 2 - width // 2)) <= 1:
                return line
        return None

    def _fraction(self, filled: int) -> float:
        lay = self.layout
        if filled <= 0:
            return 0.0
        if filled >= lay.bar_width:
            return 1.0
        return min(1.0, (filled + 0.5) / lay.fill_divisor)

    def _with_references(self, cols: np.ndarray, refs: dict[str, tuple[RGBf, RGBf]]) -> tuple[int, str, float] | None:
        best: tuple[float, int, str] | None = None
        for name, (prog, bg) in refs.items():
            dp = np.linalg.norm(cols - np.array(prog, dtype=np.float32), axis=1)
            db = np.linalg.norm(cols - np.array(bg, dtype=np.float32), axis=1)
            is_prog = dp < db
            # filled = prefix length maximising agreement with a "progress then background" shape
            agree = np.concatenate([[0], np.cumsum(is_prog)])  # progress columns in [0, k)
            bg_after = np.concatenate([np.cumsum((~is_prog)[::-1])[::-1], [0]])  # background columns in [k, n)
            score = agree + bg_after
            k = int(np.argmax(score))
            violations = len(is_prog) - int(score[k])
            err = float(np.mean(np.where(np.arange(len(is_prog)) < k, dp, db)))
            if violations > 2 or err > 40.0:
                continue
            if best is None or err < best[0]:
                best = (err, k, name)
        if best is None:
            return None
        err, k, name = best
        return k, name, max(0.0, 1.0 - err / 80.0)

    def _two_segment(self, cols: np.ndarray) -> tuple[int, float] | None:
        lay = self.layout
        lum = _luma(cols).astype(np.float64)
        n = len(lum)
        c1 = np.concatenate([[0.0], np.cumsum(lum)])
        c2 = np.concatenate([[0.0], np.cumsum(lum * lum)])
        ks = np.arange(1, n)
        left_n, right_n = ks, n - ks
        lsum, rsum = c1[ks], c1[n] - c1[ks]
        lsq, rsq = c2[ks], c2[n] - c2[ks]
        sse = np.maximum(0.0, (lsq - lsum**2 / left_n) + (rsq - rsum**2 / right_n))
        k = int(ks[int(np.argmin(sse))])
        lm, rm = lum[:k].mean(), lum[k:].mean()
        resid = float(np.sqrt(sse[k - 1] / n))
        total_sd = float(lum.std())
        if lm - rm >= lay.min_contrast and resid <= 0.35 * (lm - rm):
            return k, max(0.0, min(1.0, 1.0 - resid / max(lm - rm, 1e-6)))
        if total_sd <= lay.min_contrast / 4:
            return None  # uniform: full or empty, undecidable without references
        return None

    def read(self, pixels: np.ndarray, scale: int, *, calibrated: tuple[RGBf, RGBf] | None = None) -> BossBarRead | None:
        name = self.read_name(pixels, scale)
        cols = self.column_colours(pixels, scale)
        if cols is None:
            return None
        refs = dict(self.references)
        if calibrated is not None:
            refs = {"calibrated": calibrated}
        if refs:
            res = self._with_references(cols, refs)
            if res is None:
                return None if name is None else BossBarRead(name, None, None, None, 0.0, "bar colours do not match any reference")
            k, colour, conf = res
            return BossBarRead(name, k, self._fraction(k), None if colour == "calibrated" else colour, conf)
        if name is None:
            return None  # without references, a name is what proves a bar is there
        two = self._two_segment(cols)
        if two is None:
            return BossBarRead(name, None, None, None, 0.0, "bar edge not found (uniform bar needs reference colours)")
        k, conf = two
        return BossBarRead(name, k, self._fraction(k), None, conf)


def dragon_hp(bar: BossBar, facts: FactBase, lexicon: LangLexicon | None = None) -> float | None:
    """Dragon HP from its bar fraction and ``dragon.health``.

    None (fails closed) unless the bar's name is the dragon's name from the language
    table: without a table any boss bar (a raid, a wither) could be converted. When the
    bar colour was identified it must also be the dragon's (``DRAGON_BAR_COLOUR``).
    """
    if lexicon is None:
        return None
    dragon = lexicon.get(DRAGON_NAME_KEY)
    if dragon is None or bar.name != dragon:
        return None
    if bar.color is not None and bar.color != DRAGON_BAR_COLOUR:
        return None
    return bar.fraction * facts.num("dragon.health")


def _complete(res: BossBarRead | None) -> bool:
    return res is not None and res.name is not None and res.name.text is not None and res.fraction is not None


class BossBarSource(OverlaySource):
    """ObservationSource for the BOSSBAR channel (first bar only)."""

    channel = ObsChannel.BOSSBAR
    source_id = "perception.overlay.bossbar"

    def __init__(self, ctx: OverlayContext, references: dict[str, tuple[RGBf, RGBf]] | None = None) -> None:
        super().__init__(ctx)
        self.bar_reader = BossBarReader(ctx.reader, ctx.layout.bossbar, references)

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[BossBar]:
        px = self.ctx.game_pixels(frame)
        scale = self.ctx.scale_for(frame)
        cal = self.ctx.calibration.bossbar
        calibrated = (cal.progress_rgb, cal.background_rgb) if cal.progress_rgb and cal.background_rgb else None
        res = self.bar_reader.read(px, scale, calibrated=calibrated)  # type: ignore[arg-type]
        dim = ""
        if not _complete(res) and self.ctx.is_dimmed(frame):
            # a menu's dim covers the bar: the dimmed image is dark enough to match a bar's empty
            # (background) texture anywhere, so a partial plain read is no evidence of a bar. Only
            # what the undimmed image shows counts (a complete plain read still wins: a dark scene,
            # e.g. the End, can pass the dim test)
            und = self.ctx.undimmed_pixels(frame)
            if und is not None:
                res = self.bar_reader.read(und, scale, calibrated=calibrated)  # type: ignore[arg-type]
                dim = " (read through the menu dim)"
        if res is not None and (res.name is None or res.name.text is None) and res.filled == 0:
            # no name and no progress: an empty bar texture without its name is indistinguishable
            # from a dark scene strip (night sky, a dimmed or shadowed view)
            res = None
        if res is None:
            return self.unknown(stamp, "no boss bar visible" + dim)
        if res.name is None or res.name.text is None:
            return self.unknown(stamp, "boss bar visible but its name is unreadable" + dim)
        if res.fraction is None:
            return self.unknown(stamp, (res.detail or "boss bar fraction unreadable") + dim)
        if dim:
            return self.ok(BossBar(name=res.name.text, fraction=res.fraction, color=res.colour), stamp, res.confidence, detail="read through the menu dim (game paused or a screen is open)")
        return self.ok(BossBar(name=res.name.text, fraction=res.fraction, color=res.colour), stamp, res.confidence)
