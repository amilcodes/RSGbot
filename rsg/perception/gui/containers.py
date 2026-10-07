"""Container screens: panel location, slot grids, cursor stack, tooltip, titles, effect list.

The inventory, crafting table, furnace and chest screens draw a flat panel (bevelled,
``PanelStyle``) centred on the screen, shifted right when the recipe book is open or
(inventory only) when status effects are active. :meth:`ContainerReader.locate`
scores every layout at every candidate origin by its static pixels (slot frames: dark
top-left edge, light bottom-right edge; panel colour along the top margin and the
outline), which separates the five layouts and their shifts.

Each slot is read with :class:`rsg.perception.hud.slots.SlotReader` over the slot
background colour. The hovered slot (under the mouse) carries the white highlight; the
mouse position comes from ``Frame.meta["cursor_px"]`` (frame pixels), which the pixel
body records because it moved the cursor itself. Without it hovering is detected per
slot and the cursor stack is not read (``ScreenState.cursor = None``, i.e. unread).

A tooltip (dark translucent box near the mouse) occludes slots: occluded slots read
UNKNOWN, and the tooltip lines are kept as :class:`~rsg.core.observation.GameText`.

Empty armour and offhand slots (inventory slots 5-8 and 45) are not plain: the client draws
the slot's background sprite there (helmet / chestplate / leggings / boots / shield
silhouettes, ``item/empty_armor_slot_*`` in the jar) while the slot is empty, and only then.
Such a slot is read against the plain slot colour first (an item replaces the silhouette);
when that is UNKNOWN it is read again over the silhouette, and only an EMPTY result is
accepted from that second read. Without the texture (a texture source that lacks it) the
slot stays UNKNOWN: unknown is never empty.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Iterable

import cv2
import numpy as np

from rsg.core.items import SlotReading
from rsg.core.knowledge import FactBase
from rsg.core.observation import EffectReading, GameText
from rsg.core.version import TICKS_PER_SECOND

from rsg.core.observation import ScreenRect

from ..hud.context import FrameGeometry, HudGuiContext
from ..hud.counts import CountRead
from ..hud.icons import ICON, POTION_FAMILIES, IconMatch
from ..hud.slots import SlotAnalysis
from ..hud.sprites import Interval, sample_centres
from ..hud.textures import to_rgba
from ..text.ink import InkMode, InkSpec, sample_grid
from ..text.lexicon import LangLexicon, compile_template, normalise
from ..text.reader import LineRead, TextReader
from .layouts import ContainerLayout, GuiLayout, PanelStyle, SlotGeom, inventory_layout

_DURATION = re.compile(r"^(\d+):(\d\d)$")

POTION_DURATION_FACT = "potion.{variant}.duration_ticks"
"""FactBase id pattern of a potion variant's effect duration in ticks. Not in the core fact base
yet (request to M01 in the module notes): until it is, :func:`potion_variant_from_tooltip`
returns None (fails closed)."""
POTION_DURATION_KEY = "potion.withDuration"
"""Language key of the tooltip line ``"<effect> (<m:ss>)"``."""


def potion_variant_from_tooltip(
    lines: Iterable[GameText | str],
    lexicon: LangLexicon | None,
    facts: FactBase | None,
    family: str = "fire_resistance",
) -> str | None:
    """Resolve a potion's duration variant (``fire_resistance`` / ``long_fire_resistance``) from its tooltip.

    The tooltip carries the effect line ``potion.withDuration`` (``"<effect name> (<m:ss>)"``);
    the effect name must be the language table's ``effect.minecraft.<family>`` and the duration
    must equal one variant's ``potion.<variant>.duration_ticks`` fact exactly. Returns None when
    the line is absent, unreadable, ambiguous, or the duration facts are missing.
    """
    variants = POTION_FAMILIES.get(family)
    if lexicon is None or facts is None or not variants:
        return None
    tmpl = lexicon.get(POTION_DURATION_KEY)
    name = lexicon.get(f"effect.minecraft.{family}")
    if not tmpl or not name:
        return None
    ticks_by_variant: dict[str, int] = {}
    for v in variants:
        fid = POTION_DURATION_FACT.format(variant=v)
        if fid not in facts:
            return None  # fail closed: the durations are game numbers and must come from FactBase
        ticks_by_variant[v] = int(facts.num(fid))
    pat = compile_template(POTION_DURATION_KEY, tmpl)
    found: set[str] = set()
    for line in lines:
        text = line.text if isinstance(line, GameText) else line
        m = pat.pattern.match(normalise(text))
        if m is None or len(pat.arg_order) < 2:
            continue
        args = {idx: m.group(gi) for gi, idx in enumerate(pat.arg_order, start=1)}
        if normalise(args.get(1, "")) != normalise(name):
            continue
        d = _DURATION.match(args.get(2, "").strip())
        if d is None:
            continue
        ticks = (int(d.group(1)) * 60 + int(d.group(2))) * TICKS_PER_SECOND
        found.update(v for v, t in ticks_by_variant.items() if t == ticks)
    return found.pop() if len(found) == 1 else None


@dataclass(frozen=True)
class PanelFit:
    layout: ContainerLayout
    origin: tuple[int, int]  # container top-left (GUI units)
    origin_kind: str  # centred | effects | recipe_book
    score: float
    frames: float
    panel: float


def frame_interval(style: PanelStyle, big: bool) -> Interval:
    """Static pixels of a slot frame (18 x 18, or 26 x 26 for result slots); the item area is the slot colour."""
    n = 26 if big else 18
    rgb = np.empty((n, n, 3), np.float32)
    rgb[...] = style.slot_bg
    rgb[0, :] = style.slot_dark
    rgb[:, 0] = style.slot_dark
    rgb[-1, :] = style.slot_light
    rgb[:, -1] = style.slot_light
    rgb[0, -1] = style.slot_bg
    rgb[-1, 0] = style.slot_bg
    return Interval.exact(rgb)


def frame_edge_mask(big: bool) -> np.ndarray:
    n = 26 if big else 18
    m = np.zeros((n, n), bool)
    m[0, :] = m[-1, :] = True
    m[:, 0] = m[:, -1] = True
    m[0, -1] = m[-1, 0] = False
    return m


@dataclass(frozen=True)
class Tooltip:
    rect: tuple[int, int, int, int]  # GUI units x, y, w, h (background box)
    lines: tuple[GameText, ...]


@dataclass(frozen=True)
class ContainerRead:
    fit: PanelFit
    slots: dict[int, SlotAnalysis]
    cursor: SlotAnalysis | None
    cursor_gui: tuple[int, int] | None
    hovered: int | None
    title: str | None
    title_key: str | None
    tooltip: Tooltip | None
    effects: tuple[EffectReading, ...] | None = None  # inventory effect list (with durations)
    occluded: tuple[int, ...] = ()
    notes: dict[str, str] = field(default_factory=dict)


class ContainerReader:
    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self._probes: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
        self._static: dict[int, np.ndarray] = {}
        self._empty_bg: dict[str, Interval | None] = {}

    @property
    def gui(self) -> GuiLayout:
        return self.ctx.gui

    # -- location ------------------------------------------------------------------------------------------------
    def _probe(self, layout: ContainerLayout) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Precomputed sample points: (ys, xs, expected RGB, is-signature) for slot-frame edges, and panel points."""
        key = id(layout)
        cached = self._probes.get(key)
        if cached is not None:
            return cached
        st = self.gui.style
        ys: list[int] = []
        xs: list[int] = []
        exp: list[tuple[int, int, int]] = []
        sig: list[bool] = []
        sigset = set(layout.signature)
        for sl in layout.slots:
            n, off = (26, 5) if sl.big else (18, 1)
            iv = frame_interval(st, sl.big)
            m = frame_edge_mask(sl.big)
            for r, c in zip(*np.nonzero(m)):
                ys.append(sl.y - off + int(r))
                xs.append(sl.x - off + int(c))
                exp.append(tuple(int(v) for v in iv.lo[r, c]))
                sig.append(sl.id in sigset)
        pys = [3] * (layout.bg_w - 8) + [4] * (layout.bg_w - 8) + list(range(4, layout.bg_h - 4))
        pxs = list(range(4, layout.bg_w - 4)) * 2 + [3] * (layout.bg_h - 8)
        out = (np.array(ys), np.array(xs), np.array(exp, np.float32)[:, ::-1], np.array(sig), np.array(pys), np.array(pxs))
        self._probes[key] = out
        return out

    def score_fit(self, grid: np.ndarray, layout: ContainerLayout, origin: tuple[int, int]) -> tuple[float, float, float]:
        """(score, frame agreement, panel agreement) of ``layout`` at ``origin`` on a GUI-unit BGR grid."""
        st = self.gui.style
        ox, oy = origin
        ys, xs, exp, sig, pys, pxs = self._probe(layout)
        H, W = grid.shape[:2]
        yy, xx = ys + oy, xs + ox
        inside = (yy >= 0) & (yy < H) & (xx >= 0) & (xx < W)
        if not inside.all():
            return 0.0, 0.0, 0.0
        tol = float(st.tolerance)
        ok = np.abs(grid[yy, xx].astype(np.float32) - exp).max(axis=-1) <= tol
        frames = float(ok.mean())
        sig_frames = float(ok[sig].mean()) if sig.any() else frames
        py, pxx = pys + oy, pxs + ox
        if not ((py >= 0) & (py < H) & (pxx >= 0) & (pxx < W)).all():
            return 0.0, frames, 0.0
        cols = grid[py, pxx].astype(np.float32)
        panel_c = np.asarray(st.panel, np.float32)[::-1]
        dark_c = np.asarray(st.slot_dark, np.float32)[::-1]
        pok = (np.abs(cols - panel_c).max(axis=-1) <= tol) | (np.abs(cols - dark_c).max(axis=-1) <= tol)
        panel = float(pok.mean())
        return 0.4 * frames + 0.4 * sig_frames + 0.2 * panel, frames, panel

    def locate(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> list[PanelFit]:
        grid = pixels[scale // 2 :: scale, scale // 2 :: scale]
        fits: list[PanelFit] = []
        for layout in self.gui.containers:
            for kind, origin in self.gui.container_origins(layout, sw, sh).items():
                s, f, p = self.score_fit(grid, layout, origin)
                fits.append(PanelFit(layout, origin, kind, s, f, p))
        fits.sort(key=lambda f: -f.score)
        return fits

    # -- reading -------------------------------------------------------------------------------------------------
    def slot_bg(self) -> Interval:
        return Interval.solid(ICON, ICON, self.gui.style.slot_bg)

    def empty_sprite(self, layout: ContainerLayout, sl: SlotGeom) -> str | None:
        """The texture drawn in ``sl`` while it is empty (armour / offhand silhouettes), or None.

        A layout from an older calibration record (no ``empty_sprite`` fields) falls back to the
        default inventory layout's sprite for the same slot id.
        """
        if sl.empty_sprite is not None:
            return sl.empty_sprite
        if layout.screen is _DEFAULT_INVENTORY.screen:
            d = _DEFAULT_INVENTORY.slot(sl.id)
            if d is not None and (d.x, d.y) == (sl.x, sl.y):
                return d.empty_sprite
        return None

    def empty_background(self, sprite: str) -> Interval | None:
        """The slot colour with ``sprite`` composited over it (exact per GUI unit); None without the texture."""
        if sprite not in self._empty_bg:
            iv: Interval | None = None
            tex = self.ctx.textures.texture(sprite)
            if tex is not None and tex.ndim == 3 and tex.shape[0] >= ICON and tex.shape[1] == ICON:
                rgba = to_rgba(tex)[:ICON].astype(np.float32)  # an animated strip: frame 0
                iv = self.slot_bg().over(rgba)
            self._empty_bg[sprite] = iv
        return self._empty_bg[sprite]

    def read_slot(self, g: FrameGeometry, fit: PanelFit, sl: SlotGeom, hover: bool | None) -> SlotAnalysis:
        """One container slot at its position on ``fit``: plain slot colour first, then (slots with an
        empty-slot sprite only) the silhouette, accepting only EMPTY from the second read."""
        x, y = fit.origin[0] + sl.x, fit.origin[1] + sl.y
        a = self.ctx.slots.read(g.pixels, x, y, g.scale, self.slot_bg(), hover=hover)
        if a.reading.state.value != "unknown":
            return a
        sprite = self.empty_sprite(fit.layout, sl)
        bg = self.empty_background(sprite) if sprite is not None else None
        if bg is None:
            return a
        e = self.ctx.slots.read(g.pixels, x, y, g.scale, bg, hover=hover)
        if e.reading.state.value == "empty":
            return replace(e, detail=f"empty slot silhouette ({sprite})")
        return a

    def read(self, g: FrameGeometry, fit: PanelFit, cursor_px: tuple[float, float] | None) -> ContainerRead:
        px, s = g.pixels, g.scale
        ox, oy = fit.origin
        cursor_gui = None
        if cursor_px is not None:
            cx = int((cursor_px[0] - g.origin_px[0]) // s)
            cy = int((cursor_px[1] - g.origin_px[1]) // s)
            if 0 <= cx < g.sw and 0 <= cy < g.sh:
                cursor_gui = (cx, cy)
        hovered = None
        if cursor_gui is not None:
            for sl in fit.layout.slots:
                if ox + sl.x - 1 <= cursor_gui[0] < ox + sl.x + 17 and oy + sl.y - 1 <= cursor_gui[1] < oy + sl.y + 17:
                    hovered = sl.id
                    break
        tooltip = self.read_tooltip(g)
        cursor = None
        cursor_rect = None
        if cursor_gui is not None:
            cursor = self.read_cursor(g, fit, cursor_gui, hovered, tooltip is not None)
            if cursor.reading.state.value != "empty":
                cursor_rect = (cursor_gui[0] - 8, cursor_gui[1] - 8, 16 + 2, 16 + 2)
        slots: dict[int, SlotAnalysis] = {}
        occluded: list[int] = []
        for sl in fit.layout.slots:
            x, y = ox + sl.x, oy + sl.y
            box = (x - 1, y - 1, 18, 18)
            if (tooltip is not None and _overlap(box, tooltip.rect)) or (cursor_rect is not None and _overlap(box, cursor_rect)):
                occluded.append(sl.id)
                slots[sl.id] = SlotAnalysis(SlotReading.unknown(), _OCCLUDED, CountRead.blank(), None, False, "occluded by the tooltip or the cursor stack")
                continue
            hover: bool | None = (sl.id == hovered) if cursor_gui is not None else None
            slots[sl.id] = self.read_slot(g, fit, sl, hover)
        if hovered is not None and tooltip is not None and hovered in slots:
            slots[hovered] = self._resolve_family(slots[hovered], tooltip)
        title, key = self.read_title(g, fit)
        effects = self.read_effects(g, fit) if fit.origin_kind == "effects" else (() if fit.layout.effects_shift else None)
        return ContainerRead(fit, slots, cursor, cursor_gui, hovered, title, key, tooltip, effects, tuple(occluded))

    def _resolve_family(self, a: SlotAnalysis, tooltip: Tooltip) -> SlotAnalysis:
        """A hovered potion whose icon only names its family: the tooltip's duration line decides."""
        m = a.match
        st = a.reading.stack
        if m.family is None or st is None or m.variant is None:
            return a
        variant = potion_variant_from_tooltip(tooltip.lines, self.ctx.lexicon, self.ctx.facts, m.variant)
        if variant is None:
            return a
        resolved = replace(m, variant=variant, confidence_cap=1.0, family=None, detail="variant from the tooltip")
        return replace(a, reading=SlotReading.of(st.item, st.count, variant=variant, confidence=resolved.confidence), match=resolved, detail=resolved.detail)

    def read_cursor(self, g: FrameGeometry, fit: PanelFit, cursor_gui: tuple[int, int], hovered: int | None = None, tooltip: bool = False) -> SlotAnalysis:
        """The stack held on the mouse cursor (drawn last, at mouse - 8).

        Evidence for an empty cursor: the static panel shows through; or the hovered slot
        reads cleanly *with* its highlight (a held stack would be drawn over it, unhighlighted);
        or a tooltip is shown (the client shows tooltips only with an empty cursor).
        """
        x, y = cursor_gui[0] - 8, cursor_gui[1] - 8
        bg = self._static_background(fit, x, y)
        a = self.ctx.slots.read(g.pixels, x, y, g.scale, bg, hover=False)
        if a.reading.state.value != "unknown":
            return a
        if tooltip:
            return SlotAnalysis(SlotReading.empty(confidence=0.9), IconMatch("empty", score=0.9), CountRead.blank(), None, False, "tooltip shown: cursor empty")
        if hovered is not None:
            sl = fit.layout.slot(hovered)
            if sl is not None:
                under = self.read_slot(g, fit, sl, True)
                if under.reading.state.value != "unknown" and under.highlighted:
                    return SlotAnalysis(SlotReading.empty(confidence=0.9), IconMatch("empty", score=0.9), CountRead.blank(), None, False, "hovered slot highlight visible: cursor empty")
        return a

    def _static_map(self, layout: ContainerLayout) -> np.ndarray:
        """Expected RGB of the panel's static pixels (GUI units, panel-relative); NaN where content varies."""
        key = id(layout)
        cached = self._static.get(key)
        if cached is not None:
            return cached
        st = self.gui.style
        m = np.full((layout.bg_h, layout.bg_w, 3), np.nan, np.float32)
        m[4 : layout.bg_h - 4, 4 : layout.bg_w - 4] = st.panel
        for sl in layout.slots:
            n, off = (26, 5) if sl.big else (18, 1)
            iv = frame_interval(st, sl.big)
            y0, x0 = sl.y - off, sl.x - off
            block = iv.lo.copy()
            block[1:-1, 1:-1] = np.nan  # slot interior: an item or the hover highlight may be there
            m[y0 : y0 + n, x0 : x0 + n] = block
        self._static[key] = m
        return m

    def _static_background(self, fit: PanelFit, x: int, y: int) -> Interval:
        """What the 16 x 16 area at GUI (x, y) shows from the static panel model (unknown where content varies)."""
        m = self._static_map(fit.layout)
        ox, oy = fit.origin
        lo = np.zeros((ICON, ICON, 3), np.float32)
        hi = np.full((ICON, ICON, 3), 255.0, np.float32)
        h, w = m.shape[:2]
        ys0, xs0 = y - oy, x - ox
        ya, yb = max(0, ys0), min(h, ys0 + ICON)
        xa, xb = max(0, xs0), min(w, xs0 + ICON)
        if yb > ya and xb > xa:
            sub = m[ya:yb, xa:xb]
            known = ~np.isnan(sub[..., 0])
            tgt_lo = lo[ya - ys0 : yb - ys0, xa - xs0 : xb - xs0]
            tgt_hi = hi[ya - ys0 : yb - ys0, xa - xs0 : xb - xs0]
            tgt_lo[known] = sub[known]
            tgt_hi[known] = sub[known]
        return Interval(lo, hi)

    def read_title(self, g: FrameGeometry, fit: PanelFit) -> tuple[str | None, str | None]:
        """The container title (dark grey, no shadow) and its language key when recognised."""
        lay = fit.layout
        ox, oy = fit.origin
        s = g.scale
        y0, y1 = (oy + lay.title_y) * s, (oy + lay.title_y + 8) * s
        x0 = (ox + (lay.title_x if lay.title_x is not None else 4)) * s
        x1 = (ox + lay.bg_w - 4) * s
        band = 255 - g.pixels[y0:y1, x0:x1]  # dark text on a light panel -> bright ink
        spec = InkSpec(mode=InkMode.MIN, threshold=128)
        n = (x1 - x0) // s
        sample = sample_grid(band, 0, 0, n, s, spec)
        if not sample.codes.any():
            return None, None
        reader = self.ctx.reader
        starts = [0] if lay.title_x is not None else None
        line = reader.decode_span(sample, 0, n, mode=InkMode.MIN, starts=starts, approximate=False, free_gaps=False, stats=False)
        if line.text is None or not line.exact or line.alternatives:
            return None, None
        text = line.text
        if lay.title_x is None and abs(4 + line.start_col - (lay.bg_w - reader.font.text_width(text)) // 2) > 1:
            return None, None
        lex = self.ctx.lexicon
        key = None
        if lex is not None:
            keys = lex.keys_for_text(text)
            key = lay.title_key if lay.title_key in keys else (keys[0] if keys else None)
        return text, key

    def read_tooltip(self, g: FrameGeometry) -> Tooltip | None:
        """Find the tooltip box (near-black purple, 94 % opaque) and read its lines."""
        gl = self.gui
        grid = g.pixels[g.scale // 2 :: g.scale, g.scale // 2 :: g.scale].astype(np.int16)
        b, gg, r = grid[..., 0], grid[..., 1], grid[..., 2]
        target = np.asarray(gl.tooltip_bg, np.int16)
        # background: R and B near 16, G near 0 (plus up to 6 % of whatever is behind)
        m = (np.abs(r - target[0]) <= 18) & (np.abs(b - target[2]) <= 18) & (gg <= 18) & ((r + b) >= 2 * gg + 12)
        if m.sum() < 60:
            return None
        # the largest connected component of tooltip-coloured units is the box (text holes included)
        closed = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=4)
        if n <= 1:
            return None
        k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        x0, y0, bw, bh, area = (int(v) for v in stats[k])
        x1, y1 = x0 + bw, y0 + bh
        box = m[y0:y1, x0:x1]
        if box.size == 0 or box.mean() < 0.4 or bw < 10 or bh < 8:
            return None
        rect = (x0, y0, bw, bh)
        lines: list[GameText] = []
        region = ((x0) * g.scale, (y0) * g.scale, (x1 - x0) * g.scale, (y1 - y0) * g.scale)
        for text, conf in self.ctx.reader.read_lines(g.pixels, region, scale=g.scale, ink=InkSpec(mode=InkMode.MAX, threshold=None, otsu_floor=90)):
            if text and conf >= 0.99:
                lines.append(GameText(text=text, source="tooltip"))
        return Tooltip(rect, tuple(lines))

    def read_effects(self, g: FrameGeometry, fit: PanelFit) -> tuple[EffectReading, ...] | None:
        """Inventory status-effect list (left of the shifted panel): names and ``m:ss`` durations."""
        lex = self.ctx.lexicon
        if lex is None:
            return None
        ox, oy = fit.origin
        out: list[EffectReading] = []
        reader = self.ctx.reader
        for i in range(8):
            top = oy + i * 33
            name_line = reader.read_line(g.pixels, (ox - 124 + 28) * g.scale, (top + 6) * g.scale, g.scale, n_cols=96, ink=InkSpec(mode=InkMode.MIN, threshold=200), approximate=False)
            if name_line.text is None or not name_line.exact:
                break
            dur_line = _colour_line(g, ox - 124 + 28, top + 16, 60, EFFECT_DURATION_RGB, reader)
            effect, amp = _effect_from_name(normalise(name_line.text), lex)
            if effect is None:
                return None
            remaining = None
            if dur_line.text is not None and dur_line.exact:
                m = _DURATION.match(dur_line.text.strip())
                if m:
                    remaining = float(int(m.group(1)) * 60 + int(m.group(2)))
            out.append(EffectReading(effect=effect, remaining_s=remaining, amplifier=amp))
        return tuple(out)


EFFECT_DURATION_RGB = (0x7F, 0x7F, 0x7F)


def _colour_line(g: FrameGeometry, x: int, y: int, n: int, rgb: tuple[int, int, int], reader: TextReader, tol: int = 14) -> LineRead:
    """Read a left-aligned line whose ink is one known colour (grey text on a light panel)."""
    crop = sample_centres(g.pixels, x, y, n, 8, g.scale)
    near = np.nan_to_num(np.abs(crop - np.asarray(rgb, np.float32)), nan=255.0).max(axis=-1) <= tol
    sample = sample_grid((near * 255).astype(np.uint8), 0, 0, n, 1, InkSpec(mode=InkMode.MIN, threshold=128))
    return reader.decode_span(sample, 0, n, mode=InkMode.MIN, starts=[0], approximate=False, stats=False)


def _effect_from_name(name: str, lex: LangLexicon) -> tuple[str | None, int | None]:
    keys = [k for k in lex.keys_for_text(name) if k.startswith("effect.minecraft.")]
    if keys:
        return "minecraft:" + keys[0][len("effect.minecraft.") :], 0
    base, _, suffix = name.rpartition(" ")
    if base:
        keys = [k for k in lex.keys_for_text(base) if k.startswith("effect.minecraft.")]
        lvl = [k for k in lex.keys_for_text(suffix) if k.startswith("enchantment.level.")]
        if keys and lvl:
            return "minecraft:" + keys[0][len("effect.minecraft.") :], int(lvl[0].rsplit(".", 1)[1]) - 1
    return None, None


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


_OCCLUDED = IconMatch("unknown", detail="occluded")
_DEFAULT_INVENTORY = inventory_layout()


def slot_rects(g: FrameGeometry, fit: PanelFit) -> dict[str, ScreenRect]:
    """Frame-pixel rectangles of every slot (``slot.<id>``) and a neutral parking spot (``screen.neutral``)."""
    ox, oy = fit.origin
    out = {f"slot.{sl.id}": g.rect(ox + sl.x, oy + sl.y, 16, 16) for sl in fit.layout.slots}
    out["screen.neutral"] = g.rect(ox + fit.layout.bg_w - 10, oy + 3, 4, 3)
    return out


def recipe_toggle_rect(g: FrameGeometry, fit: PanelFit) -> ScreenRect | None:
    rt = fit.layout.recipe_toggle
    if rt is None:
        return None
    dx, dy, w, h = rt
    return g.rect(fit.origin[0] + dx, g.sh // 2 + dy, w, h)


__all__ = [
    "ContainerRead",
    "ContainerReader",
    "PanelFit",
    "SlotGeom",
    "Tooltip",
    "frame_interval",
    "recipe_toggle_rect",
    "slot_rects",
]
