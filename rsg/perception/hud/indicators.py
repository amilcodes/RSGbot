"""HUD indicators: hotbar presence and selection, offhand frame, experience, status effects,
crosshair attack indicator and the fire / lava / underwater screen overlays.

Everything here follows the same rule as the rest of the module: a value is reported
only when the pixels positively show it; otherwise the field is unknown (None).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import cv2
import numpy as np

from rsg.core.availability import untested
from rsg.core.observation import EffectReading

from ..text.decode import segments
from ..text.font import DIGITS
from ..text.ink import InkMode, InkSpec, sample_grid
from ..text.reader import TextReader
from .layout import HudLayout, SpriteRef
from .sprites import Interval, SpriteSheets, sample_centres, score
from .textures import TextureSource

DEFAULT_EFFECTS: tuple[str, ...] = (
    "fire_resistance", "regeneration", "absorption", "resistance", "poison", "wither", "hunger", "weakness", "slowness",
    "mining_fatigue", "nausea", "blindness", "speed", "night_vision", "water_breathing", "slow_falling", "strength",
    "jump_boost", "haste", "glowing", "levitation", "luck", "unluck", "conduit_power", "dolphins_grace",
    "bad_omen", "hero_of_the_village", "invisibility", "health_boost", "saturation",
)
"""Status-effect registry names (1.16.1) whose HUD icons the reader tries; icons come from the jar."""


# -- hotbar ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HotbarFrame:
    visible: bool
    score: float
    selected: int | None
    selected_score: float
    selection_margin: float


def hotbar_interval(sheets: SpriteSheets, layout: HudLayout, selected: int | None) -> Interval | None:
    """The hotbar area (GUI units, hotbar-local) as drawn: hotbar sprite, then the selection frame.

    Cached on the sprite sheets, keyed by the (hashable, frozen) hotbar layout.
    """
    key = ("hotbar", layout.hotbar, selected)
    if key not in sheets.derived:
        sheets.derived[key] = _hotbar_interval(sheets, layout, selected)
    return sheets.derived[key]


def _hotbar_interval(sheets: SpriteSheets, layout: HudLayout, selected: int | None) -> Interval | None:
    hb = layout.hotbar
    bar = sheets.sprite(hb.sprite)
    if bar is None:
        return None
    iv = Interval.unknown(hb.sprite.h, hb.sprite.w).over(bar)
    if selected is not None:
        sel = sheets.sprite(hb.selection)
        if sel is None:
            return None
        x0 = hb.selection_dx + selected * hb.slot_pitch
        y0 = (layout.hotbar.bottom - hb.selection_bottom)  # -1: one unit above the hotbar
        canvas = Interval.unknown(hb.sprite.h + 2, hb.sprite.w + 2).paste(iv, 1, 1)
        layer = np.zeros((hb.sprite.h + 2, hb.sprite.w + 2, 4), np.float32)
        lx, ly = x0 + 1, y0 + 1
        sh_, sw_ = sel.shape[:2]
        xa, ya = max(0, lx), max(0, ly)
        xb, yb = min(layer.shape[1], lx + sw_), min(layer.shape[0], ly + sh_)
        layer[ya:yb, xa:xb] = sel[ya - ly : yb - ly, xa - lx : xb - lx]
        canvas = canvas.over(layer)
        iv = canvas.crop(1, 1, hb.sprite.w, hb.sprite.h)
    return iv


def slot_background(sheets: SpriteSheets, layout: HudLayout, slot: int, selected: int | None) -> Interval | None:
    """What hotbar slot ``slot``'s 16 x 16 item area shows without an item."""
    iv = hotbar_interval(sheets, layout, selected)
    if iv is None:
        return None
    hb = layout.hotbar
    x0 = hb.item_dx + slot * hb.slot_pitch
    y0 = hb.bottom - hb.item_bottom
    return iv.crop(x0, y0, 16, 16)


def read_hotbar_frame(pixels: np.ndarray, sw: int, sh: int, scale: int, sheets: SpriteSheets, layout: HudLayout) -> HotbarFrame:
    hb = layout.hotbar
    tol = float(layout.tolerances.sprite)
    left, top = layout.hotbar_left(sw), layout.hotbar_top(sh)
    obs = sample_centres(pixels, left, top - 1, hb.sprite.w, hb.sprite.h + 1, scale)
    sel = sheets.sprite(hb.selection)
    bar = sheets.sprite(hb.sprite)
    if sel is None or bar is None or np.isnan(obs).all():
        return HotbarFrame(False, 0.0, None, 0.0, 0.0)
    items = np.zeros((hb.sprite.h, hb.sprite.w), bool)
    for n in range(hb.slots):
        x0 = hb.item_dx + n * hb.slot_pitch
        y0 = hb.bottom - hb.item_bottom
        items[y0 : y0 + 17, x0 - 1 : x0 + 18] = True  # icon, count shadow
    scores = []
    for n in range(hb.slots):
        iv = hotbar_interval(sheets, layout, n)
        assert iv is not None
        # include the row above the hotbar where the selection frame overhangs
        row = np.zeros((1, hb.sprite.w, 4), np.float32)
        x0 = hb.selection_dx + n * hb.slot_pitch
        xa, xb = max(0, x0), min(hb.sprite.w, x0 + sel.shape[1])
        row[0, xa:xb] = sel[0, xa - x0 : xb - x0]
        above = Interval.unknown(1, hb.sprite.w).over(row)
        full = Interval(np.concatenate([above.lo, iv.lo]), np.concatenate([above.hi, iv.hi]))
        mask = np.concatenate([np.ones((1, hb.sprite.w), bool), ~items])
        scores.append(score(obs, full, tol, mask))
    agree = np.array([s.agree for s in scores])
    order = np.argsort(-agree)
    best, second = int(order[0]), float(agree[order[1]]) if len(order) > 1 else 0.0
    # the slot pattern repeats every pitch: the two ends of the bar must fit on their own
    iv = hotbar_interval(sheets, layout, best)
    assert iv is not None
    ends = np.zeros((hb.sprite.h, hb.sprite.w), bool)
    ends[:, :2] = True
    ends[:, -2:] = True
    end_fit = score(obs[1:], iv, tol, ends & ~items).agree
    visible = agree[best] >= 0.85 and end_fit >= 0.9
    margin = float(agree[best] - second)
    selected = best if visible and margin >= 0.02 else None
    return HotbarFrame(bool(visible), float(agree[best]), selected, float(agree[best]), margin)


def read_offhand_frame(pixels: np.ndarray, sw: int, sh: int, scale: int, sheets: SpriteSheets, layout: HudLayout) -> tuple[bool | None, float, Interval | None]:
    """(present, score, item-area background). None when the region is outside the frame."""
    ref, fx, fy = layout.offhand_frame(sw, sh)
    spr = sheets.sprite(ref)
    if spr is None:
        return None, 0.0, None
    obs = sample_centres(pixels, fx, fy, ref.w, ref.h, scale)
    ix, iy = layout.offhand_item(sw, sh)
    dx, dy = ix - fx, iy - fy
    if np.isnan(obs[dy : dy + 16, dx : dx + 16]).any():
        return None, 0.0, None
    iv = Interval.unknown(ref.h, ref.w).over(spr)
    mask = ~np.isnan(obs).any(axis=-1)  # the frame overhangs the bottom edge by a unit
    mask[dy : dy + 17, max(0, dx - 1) : dx + 18] = False
    s = score(obs, iv, float(layout.tolerances.sprite), mask)
    present = s.agree >= 0.85
    return present, s.agree, iv.crop(dx, dy, 16, 16) if present else None


# -- experience -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class XpRead:
    bar_visible: bool
    level: int | None
    progress: float | None
    confidence: float
    detail: str = ""


def read_xp(pixels: np.ndarray, sw: int, sh: int, scale: int, sheets: SpriteSheets, layout: HudLayout, reader: TextReader) -> XpRead:
    st = layout.sprites
    bg, fg = sheets.sprite(st.xp_background), sheets.sprite(st.xp_progress)
    if bg is None or fg is None:
        return XpRead(False, None, None, 0.0, "xp sprites unavailable")
    bx, by = layout.xp_bar_origin(sw, sh)
    obs = sample_centres(pixels, bx, by, st.xp_background.w, st.xp_background.h, scale)
    if np.isnan(obs).any():
        return XpRead(False, None, None, 0.0, "xp bar outside the frame")
    tol = float(layout.tolerances.sprite)
    h_bg = Interval.unknown(*bg.shape[:2]).over(bg)
    h_fg = h_bg.over(fg)
    c_bg = h_bg.constrained()
    # the level text and its outline overhang the bar's top two rows: judge columns on the rest
    rows = slice(2, None)
    ok_bg = (h_bg.agree(obs, tol) | ~c_bg)[rows].all(axis=0)
    ok_fg = (h_fg.agree(obs, tol) | ~h_fg.constrained())[rows].all(axis=0)
    cols = obs.shape[1]
    # best split: progress columns first, background after
    pre = np.concatenate([[0], np.cumsum(ok_fg)])
    suf = np.concatenate([np.cumsum(ok_bg[::-1])[::-1], [0]])
    fit = pre + suf
    k = int(np.argmax(fit))
    agree = fit[k] / cols
    if agree < 0.9:
        return XpRead(False, None, None, float(agree), "no experience bar")
    progress = k / float(cols + 1)
    level, conf, detail = _read_level(pixels, sw, sh, scale, layout, reader)
    return XpRead(True, level, progress, min(float(agree), conf), detail)


def _read_level(pixels: np.ndarray, sw: int, sh: int, scale: int, layout: HudLayout, reader: TextReader) -> tuple[int | None, float, str]:
    """The centred level number (green with a black outline). 0 when the bar shows and no level is drawn.

    Only font rows 0-6 are used: row 7 lies on the experience bar, whose fill can share the
    level colour, and digit glyphs never use it. Only digit groups centred on the screen are
    decoded, so stray level-coloured scenery beside the number is ignored.
    """
    xp = layout.xp
    top = sh - xp.level_bottom
    half = 40
    x0 = max(0, sw // 2 - half)
    crop = sample_centres(pixels, x0, top, 2 * half, 7, scale)
    if np.isnan(crop).any():
        return None, 0.0, "level text outside the frame"
    target = np.asarray(xp.level_rgb, np.float32)
    near = (np.abs(crop - target) <= xp.level_tolerance).all(axis=-1)
    if not near.any():
        return 0, 1.0, ""
    mask = np.zeros((8, 2 * half), np.uint8)
    mask[:7] = near * 255
    sample = sample_grid(mask, 0, 0, 2 * half, 1, InkSpec(mode=InkMode.MIN, threshold=128))
    dec = reader.decoder(DIGITS)
    spans = segments(sample.codes, reader.font.space_advance + 1)
    mid = sw // 2 - x0
    for i in range(len(spans)):
        for j in range(i, len(spans)):
            s0, e0 = spans[i][0], spans[j][1]
            if s0 > mid or e0 < mid:
                continue
            line = reader.decode_span(sample, max(0, s0 - dec.max_leading_blank), min(sample.n_cols, e0 + dec.max_advance), mode=InkMode.MIN, charset=DIGITS, approximate=False, stats=False)
            if line.text is None or not line.exact or line.alternatives:
                continue
            width = reader.font.text_width(line.text)
            if x0 + line.start_col == (sw - width) // 2:
                return int(line.text), 1.0, ""
    return None, 0.0, "level-coloured ink without a centred number"


# -- status effects ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EffectSeen:
    effect: str
    harmful_row: bool
    alpha: float  # icon opacity (< 1: blinking, at most ten seconds left)
    score: float


@dataclass(frozen=True)
class EffectsRead:
    read: bool
    effects: tuple[EffectSeen, ...] = ()
    confidence: float = 0.0
    detail: str = ""

    def readings(self) -> tuple[EffectReading, ...]:
        return tuple(EffectReading(effect=f"minecraft:{e.effect}") for e in self.effects)


@dataclass(frozen=True)
class ToastSeen:
    present: bool | None  # None: cannot tell (toast sprites unavailable / region outside the frame)
    row: int | None = None
    x: int | None = None
    score: float = 0.0


class ToastDetector:
    """Finds a (possibly sliding) toast in the top-right corner from its frame sprites.

    A toast slides in horizontally, so its left edge can be anywhere between
    ``sw - width`` and the screen edge. The opaque left border is matched at every
    candidate x of each toast row that can cover the effect boxes, and the best
    candidate is confirmed on the top and bottom border rows of its visible part.
    """

    def __init__(self, sheets: SpriteSheets, layout: HudLayout) -> None:
        self.layout = layout
        t = layout.toasts
        self.frames: list[np.ndarray] = []
        for v in t.frames_v:
            spr = sheets.sprite(SpriteRef(sheet=t.sheet, u=0, v=v, w=t.width, h=t.height))
            if spr is not None and float((spr[..., 3] > 127).mean()) > 0.5:
                self.frames.append(spr)
        self.available = bool(self.frames)

    def find(self, pixels: np.ndarray, sw: int, scale: int) -> ToastSeen:
        if not self.available:
            return ToastSeen(None)
        t = self.layout.toasts
        tol = float(self.layout.tolerances.sprite)
        x0 = sw - t.width
        if x0 < 0:
            return ToastSeen(None)
        b = t.border
        n_dx = t.width - b + 1
        best = ToastSeen(False)
        for row in range(t.slots_checked):
            obs = sample_centres(pixels, x0, row * t.height, t.width, t.height, scale)
            if np.isnan(obs).any():
                return ToastSeen(None)
            # windows of the observation, one per candidate x: (n_dx, h, b, 3)
            idx = np.arange(n_dx)[:, None] + np.arange(b)[None, :]
            win = obs[:, idx].transpose(1, 0, 2, 3)
            for spr in self.frames:
                edge = spr[:, :b]
                m = edge[..., 3] > 127
                if int(m.sum()) < 8:
                    continue
                with np.errstate(invalid="ignore"):
                    ok = (np.abs(win - edge[None, ..., :3]) <= tol).all(axis=-1)  # (n_dx, h, b)
                frac = (ok & m[None]).sum(axis=(1, 2)) / float(m.sum())
                for dx in np.argsort(-frac)[:3]:
                    if frac[dx] < 0.9:
                        break
                    vis = t.width - int(dx)
                    rows = np.r_[0:2, t.height - 2 : t.height]
                    part = spr[rows, :vis]
                    pm = part[..., 3] > 127
                    with np.errstate(invalid="ignore"):
                        ok2 = (np.abs(obs[rows, int(dx) :] - part[..., :3]) <= tol).all(axis=-1)
                    conf = float((ok2 & pm).sum() / max(1, pm.sum()))
                    if pm.sum() >= 8 and conf >= 0.9:
                        sc = min(float(frac[dx]), conf)
                        if not best.present or sc > best.score:
                            best = ToastSeen(True, row, x0 + int(dx), sc)
        return best


class EffectsReader:
    """Status-effect boxes at the top right (beneficial row, then harmful row), robust to F3 boxes."""

    def __init__(self, sheets: SpriteSheets, textures: TextureSource, layout: HudLayout, names: Iterable[str] = DEFAULT_EFFECTS) -> None:
        self.layout = layout
        ef = layout.effects
        self.box = sheets.sprite(ef.box)
        icons = {}
        for n in names:
            t = textures.texture(f"mob_effect/{n}")
            if t is not None and t.shape[0] >= ef.icon_size and t.shape[1] >= ef.icon_size:
                icons[n] = t[: ef.icon_size, : ef.icon_size].astype(np.float32)
        self.names = list(icons)
        if icons and self.box is not None:
            s = ef.icon_inset
            under = self.box[s : s + ef.icon_size, s : s + ef.icon_size, :3]
            self._rgb = np.stack([icons[n][..., :3] for n in self.names])  # (N,18,18,3)
            self._a = np.stack([icons[n][..., 3] / 255.0 for n in self.names])[..., None]  # (N,18,18,1)
            self._under = under
        self.available = bool(icons) and self.box is not None
        self.toasts = ToastDetector(sheets, layout)

    def _hyp_ok(self, obs: np.ndarray, pred: np.ndarray, tol: float) -> np.ndarray:
        """Per pixel: pred matches raw, under an F3 box, or the pixel is F3 text."""
        ef = self.layout.effects
        a = ef.f3_box_alpha
        boxed = pred * (1 - a) + np.asarray(ef.f3_box_rgb, np.float32) * a
        text = (np.abs(obs - np.asarray(ef.f3_text_rgb, np.float32)) <= 12).all(axis=-1)
        with np.errstate(invalid="ignore"):
            raw = (np.abs(obs - pred) <= tol).all(axis=-1)
            box = (np.abs(obs - boxed) <= tol).all(axis=-1)
        return raw | box | text

    def _box_present(self, pixels: np.ndarray, x: int, y: int, scale: int) -> float:
        assert self.box is not None
        ef = self.layout.effects
        obs = sample_centres(pixels, x, y, ef.box.w, ef.box.h, scale)
        if np.isnan(obs).any():
            return 0.0
        m = np.ones((ef.box.h, ef.box.w), bool)
        s = ef.icon_inset
        m[s : s + ef.icon_size, s : s + ef.icon_size] = False
        m &= self.box[..., 3] > 127
        ok = self._hyp_ok(obs, self.box[..., :3], float(self.layout.tolerances.sprite))
        return float(ok[m].mean()) if m.any() else 0.0

    def _identify(self, pixels: np.ndarray, x: int, y: int, scale: int) -> tuple[str | None, float, float, float]:
        ef = self.layout.effects
        s = ef.icon_inset
        obs = sample_centres(pixels, x + s, y + s, ef.icon_size, ef.icon_size, scale)
        tol = float(self.layout.tolerances.sprite)
        f = np.asarray(ef.fade_steps, np.float32)[:, None, None, None, None]  # (F,1,1,1,1)
        pred = self._under[None, None] * (1 - f * self._a[None]) + self._rgb[None] * (f * self._a[None])  # (F,N,18,18,3)
        ok = self._hyp_ok(obs, pred, tol)  # (F,N,18,18)
        mask = self._a[..., 0] > 0.5  # (N,18,18)
        sc = (ok & mask[None]).sum(axis=(2, 3)) / np.maximum(mask.sum(axis=(1, 2)), 1)[None]  # (F,N)
        per = sc.max(axis=0)
        fi, ni = np.unravel_index(int(np.argmax(sc)), sc.shape)
        ranked = np.sort(per)[::-1]
        runner = float(ranked[1]) if ranked.size > 1 else 0.0
        return self.names[int(ni)], float(sc[fi, ni]), float(ef.fade_steps[int(fi)]), runner

    def read(self, pixels: np.ndarray, sw: int, scale: int) -> EffectsRead:
        """The effect boxes; ``read=False`` (unknown) whenever the area cannot be vouched for.

        "No effects" is a positive claim, so it needs the effect area to be visible: a toast
        (recipe unlocked, advancement) drawn over the top right hides both rows, and when
        the toast sprites are unavailable the area cannot be checked at all.
        """
        if not self.available:
            return EffectsRead(False, detail="effect icons unavailable")
        toast = self.toasts.find(pixels, sw, scale)
        if toast.present is None:
            return EffectsRead(False, detail="toast sprites unavailable: the effect area cannot be verified unobstructed")
        if toast.present:
            return EffectsRead(False, detail=f"toast over the effect area (row {toast.row}, x {toast.x})")
        found: list[EffectSeen] = []
        confs: list[float] = []
        for harmful in (False, True):
            for k in range(self.layout.effects.max_per_row):
                x, y = self.layout.effect_box(sw, k, harmful)
                if x < 0:
                    break
                present = self._box_present(pixels, x, y, scale)
                if present < 0.85:
                    if present > 0.5:
                        return EffectsRead(False, detail="effect box partly visible")
                    break
                name, sc, alpha, runner = self._identify(pixels, x, y, scale)
                if name is None or sc < 0.9 or sc - runner < 0.05:
                    return EffectsRead(False, detail=f"unrecognised effect icon at row {'harmful' if harmful else 'beneficial'} #{k}")
                found.append(EffectSeen(name, harmful, alpha, sc))
                confs.append(min(present, sc))
        return EffectsRead(True, tuple(found), min(confs) if confs else 1.0)


# -- crosshair / attack indicator ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AttackRead:
    crosshair: bool | None  # normal crosshair verified (False: debug crosshair / not drawn)
    cooldown: float | None
    confidence: float
    detail: str = ""


def _inv(a: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Crosshair blend in 0..1: out = a (1 - d) + d (1 - a)."""
    return a + d - 2 * a * d


@untested("inverting-blend model of the crosshair and attack indicator follows the client code; not yet checked on real frames")
class AttackIndicatorReader:
    def __init__(self, sheets: SpriteSheets, layout: HudLayout) -> None:
        self.layout = layout
        st = layout.sprites
        self.cross = sheets.sprite(st.crosshair)
        self.bg = sheets.sprite(st.attack_background)
        self.fg = sheets.sprite(st.attack_progress)
        self.available = self.cross is not None and self.bg is not None and self.fg is not None

    def crosshair_present(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> tuple[bool | None, float]:
        assert self.cross is not None
        cx, cy = self.layout.crosshair_origin(sw, sh)
        n = self.layout.crosshair.size
        obs = sample_centres(pixels, cx - 2, cy - 2, n + 4, n + 4, scale)
        if np.isnan(obs).any():
            return None, 0.0
        a = self.cross[..., 3] > 127
        bright = self.cross[..., :3].mean(axis=-1) > 200
        arm = a & bright
        if not arm.any():
            return None, 0.0
        tol = self.layout.crosshair.inversion_tolerance
        inv_ok = 0
        discriminative = 0
        ys, xs = np.nonzero(arm)
        for y, x in zip(ys, xs):
            oy, ox = y + 2, x + 2
            nbs = []
            for dy, dx in ((-2, 0), (2, 0), (0, -2), (0, 2)):
                yy, xx = y + dy, x + dx
                if 0 <= yy < n and 0 <= xx < n and arm[yy, xx]:
                    continue
                nbs.append(obs[oy + dy, ox + dx])
            if not nbs:
                continue
            nb = np.median(np.stack(nbs), axis=0)
            if float(np.abs(nb - 127.5).max()) < tol / 2:
                continue  # mid-grey scene: inverted and plain look alike, no evidence either way
            discriminative += 1
            inverted = float(np.abs(obs[oy, ox] + nb - 255.0).max()) <= tol
            plain = float(np.abs(obs[oy, ox] - nb).max()) <= tol
            if inverted and not plain:
                inv_ok += 1
        if discriminative < 8:
            return None, 0.0
        frac = inv_ok / discriminative
        if frac >= 0.6:
            return True, frac
        if frac <= 0.2:
            return False, frac
        return None, frac

    def read(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> AttackRead:
        if not self.available:
            return AttackRead(None, None, 0.0, "crosshair sprites unavailable")
        present, err = self.crosshair_present(pixels, sw, sh, scale)
        if not present:
            return AttackRead(present, None, 0.0, f"normal crosshair not verified (inverted fraction {err:.2f}); F3 debug crosshair, occluded or a mid-grey scene")
        assert self.bg is not None and self.fg is not None
        cr = self.layout.crosshair
        ix, iy = self.layout.indicator_origin(sw, sh)
        obs = sample_centres(pixels, ix, iy - 1, cr.indicator_width, cr.indicator_height + 2, scale)
        if np.isnan(obs).any():
            return AttackRead(True, None, 0.0, "indicator outside the frame")
        above, strip, below = obs[0] / 255.0, obs[1:-1] / 255.0, obs[-1] / 255.0
        rows = strip.shape[0]
        t = (np.arange(rows, dtype=np.float32) + 1) / (rows + 1)
        scene = above[None] * (1 - t[:, None, None]) + below[None] * t[:, None, None]
        a_bg = self.bg[:rows, :, :3] / 255.0 * (self.bg[:rows, :, 3:4] / 255.0)
        a_fg = self.fg[:rows, :, :3] / 255.0 * (self.fg[:rows, :, 3:4] / 255.0)
        r_none = np.abs(strip - scene).max(axis=-1).mean(axis=0)  # per column
        under = _inv(a_bg, scene)  # the background strip is drawn first, the progress over it (both inverting)
        r_bg = np.abs(strip - under).max(axis=-1).mean(axis=0)
        r_fg = np.abs(strip - _inv(a_fg, under)).max(axis=-1).mean(axis=0)
        cols = strip.shape[1]
        costs = [float(r_fg[:l].sum() + r_bg[l:].sum()) for l in range(cols + 1)]
        l = int(np.argmin(costs))
        none_cost = float(r_none.sum())
        if none_cost <= costs[l] * 0.8:
            return AttackRead(True, 1.0, 0.8, "indicator not drawn: attack charged")
        if costs[l] / cols > 0.12:
            return AttackRead(True, None, 0.0, "indicator does not fit")
        if costs[l] > none_cost * 0.8:
            return AttackRead(True, None, 0.0, "indicator ambiguous against the scene")
        return AttackRead(True, l / float(cr.progress_divisor), 0.8)


# -- screen overlays --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OverlayRead:
    """Screen-overlay evidence. The booleans are None unless the thresholds are validated."""

    on_fire: bool | None
    in_lava: bool | None
    underwater: bool | None
    fire_fraction: float
    lava_fraction: float
    water_fraction: float
    validated: bool = False
    detail: str = ""
    clearly_dry: bool = False  # validated, and water-blue far below the "not underwater" threshold


def _ternary(v: float, on: float, off: float) -> bool | None:
    if v >= on:
        return True
    if v <= off:
        return False
    return None


@untested("fire / lava / underwater colour thresholds are heuristics measured on synthetic scenes only; calibrate on real frames")
def read_overlays(pixels: np.ndarray, sw: int, sh: int, scale: int, layout: HudLayout) -> OverlayRead:
    """Colour statistics of the world view (HUD rows excluded). Heuristic; see OverlayThresholds.

    The fractions are always measured (calibration runs record them), but the ternary
    flags are published only when ``layout.overlays.validated`` is set by a practice-mod
    validated calibration. Even then the rules are conservative:

    * underwater needs water-blue in *both* halves of the view, with bright sky-like
      blue excluded (looking up at the sky is not being underwater);
    * "clearly dry" (what lets a hidden bubble row mean full air) needs almost no water-blue
      in either half *and* a view that is not murky (mostly dark or nearly uniform), since
      biome water fog is not always blue (swamps: dark olive) and deep water is near black;
    * in-lava needs orange fog in both halves (looking down at a lava lake fills only
      part of the view, and the fog covers all of it);
    * on-fire comes from flames in both lower corners, and is unknown when the lower
      middle is orange too (a lava surface there looks like flames) unless the lava fog
      is seen.
    """
    th = layout.overlays
    hud_top = (sh - 50) * scale
    view = pixels[: max(1, hud_top)]
    step = max(1, scale * 4)
    small = np.ascontiguousarray(view[::step, ::step])
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)  # H 0..179, S, V 0..255
    hh, ss, vv = hsv[..., 0].astype(np.int32), hsv[..., 1].astype(np.int32), hsv[..., 2].astype(np.int32)
    flame = (hh >= 5) & (hh <= 28) & (ss >= 128) & (vv >= 180)
    w = small.shape[1]
    hgt = small.shape[0]
    upper, lower = slice(0, max(1, hgt // 2)), slice(hgt // 2, hgt)
    left = flame[lower, : int(w * 0.35)]
    right = flame[lower, int(w * 0.65) :]
    fire = float(min(left.mean() if left.size else 0.0, right.mean() if right.size else 0.0))
    lava_px = (hh <= 17) & (ss >= 150) & (vv >= 90)
    lava = float(min(lava_px[upper].mean(), lava_px[lower].mean())) if lava_px.size else 0.0
    sky = (hh >= 95) & (hh <= 125) & (vv >= th.sky_value_min) & (ss <= th.sky_saturation_max)
    water_px = (hh >= 95) & (hh <= 125) & (ss >= 90) & ~sky
    water = float(min(water_px[upper].mean(), water_px[lower].mean())) if water_px.size else 0.0
    water_any = float(max(water_px[upper].mean(), water_px[lower].mean())) if water_px.size else 0.0
    # murky: mostly dark or nearly uniform (swamp water fog is dark olive, deep water near black)
    murky = bool(vv.size) and (float((vv < th.murky_value_max).mean()) >= th.murky_fraction or float(vv.std()) < th.murky_value_std)
    if not th.validated:
        return OverlayRead(None, None, None, fire, lava, water, False, "overlay thresholds not validated on real frames: flags unknown")
    in_lava = _ternary(lava, th.lava_fraction_on, th.lava_fraction_off)
    on_fire = _ternary(fire, th.fire_fraction_on, th.fire_fraction_off)
    mid = lava_px[lower, int(w * 0.35) : int(w * 0.65)]
    middle_orange = float(mid.mean()) if mid.size else 0.0
    if in_lava is True:
        on_fire = True  # standing in lava sets the player on fire
    elif on_fire is True and middle_orange >= th.lava_fraction_off:
        on_fire = None  # a lava lake in view imitates the corner flames
    return OverlayRead(
        on_fire=on_fire,
        in_lava=in_lava,
        underwater=_ternary(water, th.water_fraction_on, th.water_fraction_off),
        fire_fraction=fire,
        lava_fraction=lava,
        water_fraction=water,
        validated=True,
        clearly_dry=water_any <= 0.5 * th.water_fraction_off and not murky,
    )
