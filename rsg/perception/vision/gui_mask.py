"""GUI exclusion for the scene detectors: HUD geometry, overlay text boxes, toasts, container panels.

Everything the 1.16.1 client draws on top of the world (the hotbar, hearts and hunger
drumsticks, the F3 text columns, chat, subtitles, toasts, an open container) is drawn in
GUI pixels: integer multiples of the GUI scale ``gs``, from the top-left of the game
content area. None of it is scene, and the live bring-up showed every one of these
producing hazard or hitbox false positives (drumsticks and hotbar slots as lava/magma,
F3 glyphs as hitbox outlines, the scene seen through the translucent F3 boxes as lava).

The body can pass overlay rectangles in ``Frame.meta`` (``perception.exclude_rects``);
this module finds the overlays from the GUI scale and the pixels alone, so the detectors
stay silent on GUI even without those hints:

* HUD (fixed geometry, :func:`hud_rects`): the hotbar (182 x 22, with the off-hand slot
  either side and the 24 x 24 selection frame), the XP bar and level, and the status rows
  (hearts, armour, hunger, air, mount health) up to ``status_rows_gui`` above the hotbar.
  Present whenever the HUD is shown, so always excluded.
* F3 line boxes (:func:`f3_line_rects`): the debug screen measured at its fixed layout.
  Line ``i`` of either column sits at ``y = 2 + 9 i`` GUI px on its own translucent box
  (``#505050``, alpha ``0x90``), so each box is found from the glyphs inside it and only the
  boxes are excluded: the scene between the line ends, below the last line and the whole
  centre of the view stays usable. When the body says the overlay is open
  (``debug_screen=True``) but no line is found at the hinted GUI scale, the other scales are
  tried (a wrong hint); with no line at any scale (the overlay closing, an unreadable frame)
  both F3 column bands are excluded instead (:func:`f3_column_rects`).
* Overlay text lines (:func:`text_line_rects`): GUI-scale-aligned glyph cells in the text
  colours (F3 grey ``#E0E0E0``, white, the formatting colours) grouped into rows 5-9 GUI px
  tall, then grown to the translucent background box behind them (F3: one line box per
  text line; chat: the full chat width from the left edge; subtitles, the action bar and
  the held-item name: a margin around the text).
* Toasts (:func:`toast_rects`): the 160 x 32 frame at the top-right (``y = 32 i``),
  recognised by its uniform one-GUI-pixel outline (the left column and the top row), also
  while it slides in.
* Container panels (:func:`panel_rects`): the flat ``#C6C6C6`` background of an open
  inventory / container screen (item icons such as a lava bucket sit on it).

All sizes are vanilla 1.16.1 GUI layout constants (tuning values, not game facts); the
module only needs the GUI scale, and falls back to the "Auto" scale rule when it is
unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ..text.ink import auto_gui_scale  # the one definition; re-exported here for the detectors
from .frame_ops import exclusion_mask
from .hints import Rect

PANEL_GREY = 198  # container background 0xC6C6C6
FORMAT_COLOURS = (  # saturated formatting colours (RGB): gold, blue, green, aqua, red, light purple, yellow
    (255, 170, 0),
    (85, 85, 255),
    (85, 255, 85),
    (85, 255, 255),
    (255, 85, 85),
    (255, 85, 255),
    (255, 255, 85),
)


@dataclass(frozen=True)
class GuiMaskConfig:
    """Vanilla 1.16.1 HUD layout (GUI px) and detection thresholds (tuning values)."""

    hud: bool = True
    f3: bool = True
    text: bool = True
    toasts: bool = True
    panels: bool = True
    hotbar_half_width: int = 91
    offhand_width: int = 29  # off-hand slot drawn 29 GUI px beside the hotbar (either side)
    status_rows_gui: int = 52  # hearts / armour / hunger / air rows: from sh - 52 to the bottom
    status_margin_gui: int = 1
    # F3 debug screen (DebugHud; the same numbers as calibration.layout.F3Layout)
    f3_top_y: int = 2  # line i's text at y = 2 + 9 i; its box covers rows [y - 1, y + 8)
    f3_line_pitch: int = 9
    f3_left_x: int = 2  # left text origin; its box spans [1, 3 + width)
    f3_right_margin: int = 2  # right text ends 2 before the scaled width; its box spans [sw - 3 - width, sw - 1)
    f3_max_lines: int = 48
    f3_box_max_v: int = 162  # brightest box pixel: 0x50 * 0x90/255 + 255 * (1 - 0x90/255) = 156, plus capture margin
    f3_max_gap: int = 12  # empty columns inside one line (a double space is 9; the two columns are >= 13 apart)
    f3_start_slack: int = 4  # the first left / last right glyph lies this close to the text origin / end
    f3_pad_gui: int = 1  # margin around each measured box
    f3_anchor_cols: int = 12  # GUI columns at a line's anchored end whose glyphs must be GUI-pixel blocks ...
    f3_max_mixed: float = 0.15  # ... at most this share of glyph blocks partly text (a wrong GUI scale mixes them)
    f3_search_scales: tuple[int, ...] = (2, 3, 4, 5, 6, 7, 8)  # tried when the overlay is open but absent at the hinted scale (1: no blocks to verify)
    f3_fallback_lines: tuple[int, int] = (30, 20)  # band heights (lines) when the overlay is open but unmeasured
    f3_fallback_width: float = 0.6  # band widths (fraction of the frame): the widest live left line reached 0.54
    # text
    text_min_v: int = 196  # neutral glyph pixels at least this bright (F3 grey 224, white 255)
    text_max_spread: int = 14  # max - min channel for "neutral"
    format_tol: int = 6  # a formatting colour channel within this of 0 / 85 / 170 / 255
    cell_fill: float = 0.45  # fraction of a GUI cell covered by text pixels to count as a glyph cell
    line_min_h: int = 5
    line_max_h: int = 9
    line_min_w: int = 4
    line_min_cells: int = 6
    line_max_density: float = 0.8
    word_gap: int = 9  # glyphs closer than this (GUI px) belong to one line (space advance 4, glyph spacing 1)
    white_min_v: int = 240  # chat / subtitle / action-bar text is white; F3 text is grey (224)
    glyph_max_w: int = 7  # widest glyph (cells) in a white text line
    shadow_tol: int = 10  # drop shadow of white text: neutral #3F3F3F
    shadow_min_ratio: float = 0.2  # white lines need this fraction of white cells with a shadow below-right ...
    dark_bg_max_v: int = 64  # ... or (subtitles, at the right edge) a dark box around them
    dark_bg_min_ratio: float = 0.6
    crosshair_half_gui: int = 9  # nothing at the screen centre is overlay text
    box_pad_x: int = 2
    box_pad_top: int = 2
    box_pad_bottom: int = 2
    chat_width_gui: int = 324  # default chat width 320 + background padding
    chat_left_max: int = 4  # a line starting this close to the left edge in the lower half is chat
    # toasts
    toast_w: int = 160
    toast_h: int = 32
    max_toasts: int = 5
    toast_uniform_tol: float = 10.0
    # panels
    panel_tol: int = 3
    panel_min_w: int = 120
    panel_min_h: int = 60
    panel_min_fill: float = 0.35


@dataclass(frozen=True)
class GuiExclusion:
    """GUI regions found in one frame (frame pixels, (x, y, w, h))."""

    gui_scale: int
    hud: tuple[Rect, ...] = ()
    text: tuple[Rect, ...] = ()
    toasts: tuple[Rect, ...] = ()
    panels: tuple[Rect, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)
    f3: tuple[Rect, ...] = ()  # F3 line boxes measured at the layout (or the two column bands: f3_fallback)
    f3_fallback: bool = False  # the overlay is open but no line was found at the layout: the column bands are excluded

    @property
    def rects(self) -> tuple[Rect, ...]:
        return (*self.hud, *self.f3, *self.text, *self.toasts, *self.panels)

    @property
    def gui_screen(self) -> bool:
        """A container panel is open: the 3D view is (mostly) covered."""
        return bool(self.panels)

    def keep(self, shape: tuple[int, int]) -> np.ndarray | None:
        """uint8 mask (255 = usable scene) of a (h, w) frame."""
        return exclusion_mask(shape, self.rects)


def _scaled(width: int, height: int, gs: int) -> tuple[int, int]:
    return -(-width // gs), -(-height // gs)


def _to_px(r: tuple[int, int, int, int], gs: int, width: int, height: int) -> Rect | None:
    """(x0, y0, x1, y1) in GUI px -> clipped (x, y, w, h) in frame px."""
    x0, y0, x1, y1 = r
    px0, py0 = max(0, x0 * gs), max(0, y0 * gs)
    px1, py1 = min(width, x1 * gs), min(height, y1 * gs)
    if px1 <= px0 or py1 <= py0:
        return None
    return (px0, py0, px1 - px0, py1 - py0)


def hud_rects(width: int, height: int, gui_scale: int, cfg: GuiMaskConfig | None = None) -> list[Rect]:
    """The hotbar, off-hand slots, XP bar and status rows (frame px)."""
    cfg = cfg or GuiMaskConfig()
    gs = max(1, int(gui_scale))
    sw, sh = _scaled(width, height, gs)
    cx = sw // 2
    m = cfg.status_margin_gui
    left = cx - cfg.hotbar_half_width - cfg.offhand_width - m
    right = cx + cfg.hotbar_half_width + cfg.offhand_width + m
    r = _to_px((left, sh - cfg.status_rows_gui - m, right, sh), gs, width, height)
    return [r] if r is not None else []


# --- F3 debug screen --------------------------------------------------------------------------------------


def f3_line_rects(bgr: np.ndarray, gui_scale: int, cfg: GuiMaskConfig | None = None, *, cells: np.ndarray | None = None) -> list[Rect]:
    """The F3 line boxes, measured at the 1.16.1 DebugHud layout (frame px, padded by ``f3_pad_gui``).

    Line ``i`` of a column is drawn at ``y = 2 + 9 i`` GUI px: a box ``fill(x0, y - 1, x1, y + 8)``
    in ``0x90505050``, then the text (``#E0E0E0``, no shadow; block-state values green / red).
    Left: text at ``x = 2``, box ``[1, 3 + width)``. Right: text ending 2 before the scaled width
    ``sw``, box ``[sw - 3 - width, sw - 1)``. Inside a box a non-glyph pixel is the blend
    ``0x50 * 0.565 + scene * 0.435``, at most ~156 per channel whatever the scene ("box-dark",
    ``<= f3_box_max_v``). A GLYPH column of a line has a text-coloured cell in the glyph rows,
    every one of its nine box rows glyph or box-dark, and at least one box-dark cell (a bright
    solid surface such as snow, sky or quartz has none). A line is present when its padding
    column (``x = 1``; ``sw - 2``: box only, never text) is box-dark in all nine rows and a glyph
    column starts within ``f3_start_slack`` of the text origin (end); it grows glyph column by
    glyph column across gaps of at most ``f3_max_gap`` columns, and its box ends two columns past
    the last glyph (the advance spacing and the box padding). Scene columns beside a box extend a
    line only when they look like glyphs over a box-dark column (birch bark: over-masking, never
    a missed box). Blank lines have no box and are skipped; the scan stops at the frame bottom.
    A line must also be drawn at THIS GUI scale: the glyphs in its first (left) / last (right)
    ``f3_anchor_cols`` columns fill whole ``gs x gs`` pixel blocks (:func:`_gui_aligned`); at a
    wrong scale nothing is found, and the caller's fallback applies.
    """
    cfg = cfg or GuiMaskConfig()
    gs = max(1, int(gui_scale))
    h, w = bgr.shape[:2]
    img = cells if cells is not None else cell_image(bgr, gs)
    text, _, _, _ = text_cells(bgr, gs, cfg, cells=img)
    ch, cw = text.shape
    dark = (img.max(axis=2) <= cfg.f3_box_max_v) & ~text
    fit = text | dark
    sw = -(-w // gs)  # the client's scaled width (ceil): the right column is aligned to it
    lx = cfg.f3_left_x
    rx = sw - cfg.f3_right_margin  # right text end (exclusive, incl. the last advance's spacing column)
    step = cfg.f3_max_gap + 1  # consecutive glyph columns at most this far apart belong to one line
    p = cfg.f3_pad_gui
    out: list[Rect] = []
    for i in range(cfg.f3_max_lines):
        top = cfg.f3_top_y + cfg.f3_line_pitch * i
        r0, r1 = top - 1, top + cfg.f3_line_pitch - 1  # box rows; glyph rows are [top, r1)
        if r0 < 0:
            continue
        if r1 > ch:
            break
        boxdark = dark[r0:r1]
        cols = np.flatnonzero(text[top:r1].any(axis=0) & fit[r0:r1].all(axis=0) & boxdark.any(axis=0))
        if cols.size == 0:
            continue
        left = cols[cols >= lx]
        if 0 < lx <= cw and boxdark[:, lx - 1].all() and left.size and left[0] <= lx + cfg.f3_start_slack:
            brk = np.flatnonzero(np.diff(left) > step)
            last = int(left[brk[0]]) if brk.size else int(left[-1])
            if _gui_aligned(bgr, gs, cfg, lx, min(last + 1, lx + cfg.f3_anchor_cols), top, r1):
                r = _to_px((lx - 1 - p, r0 - p, last + 3 + p, r1 + p), gs, w, h)
                if r is not None:
                    out.append(r)
        right = cols[cols <= rx - 2]
        if 0 <= rx < cw and boxdark[:, rx].all() and right.size and right[-1] >= rx - 2 - cfg.f3_start_slack:
            brk = np.flatnonzero(np.diff(right) > step)
            first = int(right[brk[-1] + 1]) if brk.size else int(right[0])
            if _gui_aligned(bgr, gs, cfg, max(first, rx - 1 - cfg.f3_anchor_cols), rx - 1, top, r1):
                r = _to_px((first - 1 - p, r0 - p, sw - 1 + p, r1 + p), gs, w, h)
                if r is not None:
                    out.append(r)
    return out


def _gui_aligned(bgr: np.ndarray, gs: int, cfg: GuiMaskConfig, x0: int, x1: int, y0: int, y1: int) -> bool:
    """The text pixels of GUI cells ``[x0, x1) x [y0, y1)`` fill whole ``gs x gs`` blocks: the glyphs
    are drawn at this GUI scale. A frame drawn at another scale (or a scene texture) leaves blocks
    partly text; more than ``f3_max_mixed`` of them rejects the line. Scale 1 is trivially aligned."""
    if gs <= 1:
        return True
    reg = bgr[y0 * gs : y1 * gs, x0 * gs : x1 * gs]
    hh, ww = (reg.shape[0] // gs) * gs, (reg.shape[1] // gs) * gs
    if hh == 0 or ww == 0:
        return False
    t = text_cells(reg, 1, cfg, cells=reg[:hh, :ww])[0].reshape(hh // gs, gs, ww // gs, gs)
    some, full = t.any(axis=(1, 3)), t.all(axis=(1, 3))
    n = int(some.sum())
    return n > 0 and int((some & ~full).sum()) <= cfg.f3_max_mixed * n


def f3_column_rects(width: int, height: int, gui_scale: int, cfg: GuiMaskConfig | None = None) -> list[Rect]:
    """Both F3 column bands (frame px): where the overlay may be when its lines cannot be measured."""
    cfg = cfg or GuiMaskConfig()
    gs = max(1, int(gui_scale))
    bw = int(np.ceil(width * cfg.f3_fallback_width))
    nl, nr = cfg.f3_fallback_lines
    out: list[Rect] = []
    for n, x0 in ((nl, 0), (nr, width - bw)):
        hh = min(height, (cfg.f3_top_y + n * cfg.f3_line_pitch) * gs)
        if hh > 0 and bw > 0:
            out.append((x0, 0, bw, hh))
    return out


# --- overlay text --------------------------------------------------------------------------------------


def cell_image(bgr: np.ndarray, gs: int) -> np.ndarray:
    """One BGR sample per GUI pixel (its centre): GUI drawing is uniform within a cell."""
    o = max(0, gs // 2)
    return np.ascontiguousarray(bgr[o::gs, o::gs]) if gs > 1 else bgr


def text_cells(bgr: np.ndarray, gs: int, cfg: GuiMaskConfig | None = None, *, cells: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """bool maps over GUI cells: (text-coloured cells, white cells, drop-shadow cells, dark cells).

    Text colours: the F3 grey (#E0E0E0, no shadow), white (chat, subtitles, action bar,
    titles) and the saturated formatting colours (gold, red, green, ...). Shadow cells are
    the neutral #3F3F3F the client draws one GUI px below-right of white text.
    """
    cfg = cfg or GuiMaskConfig()
    img = cells if cells is not None else cell_image(bgr, gs)
    b, g, r = (img[..., i].astype(np.int16) for i in range(3))
    mn = np.minimum(np.minimum(b, g), r)
    mx = np.maximum(np.maximum(b, g), r)
    spread = mx - mn
    neutral = spread <= cfg.text_max_spread
    text = neutral & (mn >= cfg.text_min_v)
    white = text & (mn >= cfg.white_min_v)
    sat = (mx >= 250) & (spread >= 150)
    if sat.any():
        fmt = np.zeros(img.shape[:2], bool)
        for col in FORMAT_COLOURS:
            fmt |= (np.abs(r - col[0]) <= cfg.format_tol) & (np.abs(g - col[1]) <= cfg.format_tol) & (np.abs(b - col[2]) <= cfg.format_tol)
        text |= fmt & sat
    shadow = neutral & (np.abs(mx - 63) <= cfg.shadow_tol)
    dark = mx <= cfg.dark_bg_max_v
    return text, white, shadow, dark


def text_line_rects(bgr: np.ndarray, gui_scale: int, cfg: GuiMaskConfig | None = None, *, cells: np.ndarray | None = None) -> list[Rect]:
    """Rows of glyph cells (overlay text) grown to their background boxes (frame px)."""
    cfg = cfg or GuiMaskConfig()
    gs = max(1, int(gui_scale))
    h, w = bgr.shape[:2]
    cells, white, shadow, dark = text_cells(bgr, gs, cfg, cells=cells)
    if not cells.any():
        return []
    sh, sw = cells.shape
    # thin bright structures only: a solid bright area (sky, snow; 4 x 4 GUI px or more) is not text
    solid = cv2.erode(cells.astype(np.uint8), np.ones((4, 4), np.uint8))
    solid = cv2.dilate(solid, np.ones((4, 4), np.uint8)) > 0
    cells = cells & ~solid
    joined = cv2.morphologyEx(cells.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((1, cfg.word_gap), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    out: list[Rect] = []
    boxes: list[tuple[int, int, int, int]] = []
    for i in range(1, n):
        x, y, cw, ch, _ = (int(v) for v in stats[i])
        if not (cfg.line_min_h <= ch <= cfg.line_max_h) or cw < cfg.line_min_w:
            continue
        if abs(x + cw / 2 - sw / 2) < cw / 2 + cfg.crosshair_half_gui and abs(y + ch / 2 - sh / 2) < ch / 2 + cfg.crosshair_half_gui:
            continue  # the inverted-colour crosshair (or the F3 gizmo), never overlay text
        reg = labels[y : y + ch, x : x + cw] == i
        k = int((cells[y : y + ch, x : x + cw] & reg).sum())
        if k < cfg.line_min_cells or k > cfg.line_max_density * cw * ch:
            continue
        # glyphs: at least two inter-glyph gaps (empty columns) or a narrow single glyph pair
        cols = (cells[y : y + ch, x : x + cw] & reg).any(axis=0)
        gaps = int(np.count_nonzero(np.diff(cols.astype(np.int8)) == -1))
        if gaps < 1 and cw > 2 * cfg.line_max_h:
            continue
        x0, x1 = x - cfg.box_pad_x, x + cw + cfg.box_pad_x
        y0, y1 = y - cfg.box_pad_top, y + ch + cfg.box_pad_bottom
        wsel = white[y : y + ch, x : x + cw] & reg
        nw = int(wsel.sum())
        is_white = nw >= 0.5 * k  # chat / subtitles (white); F3 is grey
        if is_white:
            # white text is a row of separate glyphs (at most glyph_max_w cells wide) with a drop
            # shadow (or, for subtitles, a dark box); white F3+B hitbox lines are long strokes
            gn, _, gstats, _ = cv2.connectedComponentsWithStats((cells[y : y + ch, x : x + cw] & reg).astype(np.uint8), connectivity=8)
            if gn - 1 < 2 or int(gstats[1:, cv2.CC_STAT_WIDTH].max()) > cfg.glyph_max_w:
                continue
            ys, xs = np.nonzero(wsel)
            ys2, xs2 = np.minimum(ys + y + 1, sh - 1), np.minimum(xs + x + 1, sw - 1)
            shadowed = shadow[ys2, xs2] & ~white[ys2, xs2]
            if shadowed.sum() < cfg.shadow_min_ratio * nw:
                right = x + cw >= sw - cfg.chat_left_max - 2 and y > sh // 2
                yy0, yy1, xx0, xx1 = max(0, y - 1), min(sh, y + ch + 1), max(0, x - 1), min(sw, x + cw + 1)
                bg = ~cells[yy0:yy1, xx0:xx1]
                if not right or not bg.any() or dark[yy0:yy1, xx0:xx1][bg].mean() < cfg.dark_bg_min_ratio:
                    continue
        if x <= cfg.chat_left_max and is_white:
            x0, x1 = 0, max(x1, cfg.chat_width_gui)  # chat: the background spans the chat width
        elif x <= cfg.chat_left_max:
            x0 = 0  # F3 left column: its box starts at the left edge
        elif x + cw >= sw - cfg.chat_left_max:
            x1 = sw  # F3 right column / subtitles: box reaches the right edge
        boxes.append((x0, y0, x1, y1))
    for x0, y0, x1, y1 in _merge_rows(boxes, cfg.word_gap):
        r = _to_px((x0, y0, x1, y1), gs, w, h)
        if r is not None:
            out.append(r)
    return out


def _merge_rows(boxes: list[tuple[int, int, int, int]], gap: int) -> list[tuple[int, int, int, int]]:
    """Merge text boxes of one row (same band, horizontal gap <= ``gap``): one background box per line."""
    out: list[list[int]] = []
    for b in sorted(boxes, key=lambda t: (t[1], t[0])):
        for o in out:
            if abs(o[1] - b[1]) <= 1 and abs(o[3] - b[3]) <= 1 and b[0] - o[2] <= gap and o[0] - b[2] <= gap:
                o[0], o[1], o[2], o[3] = min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])
                break
        else:
            out.append(list(b))
    return [tuple(o) for o in out]  # type: ignore[misc]


# --- toasts -------------------------------------------------------------------------------------------------


def toast_rects(bgr: np.ndarray, gui_scale: int, cfg: GuiMaskConfig | None = None, *, cells: np.ndarray | None = None) -> list[Rect]:
    """Toast frames at the top-right: a uniform one-GUI-pixel outline (left column + top row)."""
    cfg = cfg or GuiMaskConfig()
    gs = max(1, int(gui_scale))
    h, w = bgr.shape[:2]
    img = (cells if cells is not None else cell_image(bgr, gs)).astype(np.float32)
    sh, sw = img.shape[:2]
    tw, th = cfg.toast_w, cfg.toast_h
    out: list[Rect] = []
    for i in range(cfg.max_toasts):
        y0 = i * th
        if y0 + th > sh:
            break
        found = None
        for x0 in range(max(0, sw - tw), max(0, sw - 24)):  # resting position first, then sliding in
            col = img[y0 + 1 : y0 + th - 1, x0]
            if np.ptp(col, axis=0).max() > cfg.toast_uniform_tol:
                continue
            top = img[y0, x0 + 1 : min(sw, x0 + tw) - 1]
            if top.shape[0] < 16 or np.ptp(top, axis=0).max() > cfg.toast_uniform_tol:
                continue
            if np.abs(col.mean(axis=0) - top.mean(axis=0)).max() > cfg.toast_uniform_tol:
                continue  # the outline is one colour
            outside = img[y0 + 1 : y0 + th - 1, x0 - 1] if x0 > 0 else None
            if outside is not None and np.abs(outside.mean(axis=0) - col.mean(axis=0)).max() <= cfg.toast_uniform_tol and np.ptp(outside, axis=0).max() <= cfg.toast_uniform_tol:
                continue  # a uniform area, not a frame edge
            found = x0
            break
        if found is None:
            if i == 0:
                continue
            break  # toasts stack from the top: no toast in slot i means none below (slot 0 may be sliding out)
        r = _to_px((found - 1, y0, sw, y0 + th + 1), gs, w, h)
        if r is not None:
            out.append(r)
    return out


# --- container panels ---------------------------------------------------------------------------------------


def panel_rects(bgr: np.ndarray, gui_scale: int, cfg: GuiMaskConfig | None = None, *, cells: np.ndarray | None = None) -> list[Rect]:
    """Flat #C6C6C6 container / inventory panels (frame px)."""
    cfg = cfg or GuiMaskConfig()
    gs = max(1, int(gui_scale))
    h, w = bgr.shape[:2]
    img = (cells if cells is not None else cell_image(bgr, gs)).astype(np.float32)
    m = (np.abs(img - PANEL_GREY) <= cfg.panel_tol).all(axis=2).astype(np.uint8)
    if not m.any():
        return []
    n, _, stats, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)), connectivity=8)
    out: list[Rect] = []
    for i in range(1, n):
        x, y, cw, ch, area = (int(v) for v in stats[i])
        if cw < cfg.panel_min_w or ch < cfg.panel_min_h or area < cfg.panel_min_fill * cw * ch:
            continue
        r = _to_px((x - 2, y - 2, x + cw + 2, y + ch + 2), gs, w, h)
        if r is not None:
            out.append(r)
    return out


def gui_exclusion(bgr: np.ndarray, gui_scale: int | None = None, cfg: GuiMaskConfig | None = None, *, debug_screen: bool | None = None) -> GuiExclusion:
    """All GUI regions of a game frame (content area only, no window title bar).

    ``debug_screen``: the body's word on the F3 overlay. The F3 line boxes are measured in every
    frame whatever it says. True with no line at the hinted scale: the other GUI scales are tried
    (``f3_search_scales``); with none at any, both F3 column bands are excluded instead
    (``GuiExclusion.f3_fallback``), so an open overlay that cannot be measured is never read as
    scene."""
    cfg = cfg or GuiMaskConfig()
    h, w = bgr.shape[:2]
    notes: list[str] = []
    gs = int(gui_scale) if gui_scale else 0
    if gs <= 0:
        gs = auto_gui_scale(w, h)
        notes.append(f"GUI scale unknown: Auto rule gives {gs}")
    hud = hud_rects(w, h, gs, cfg) if cfg.hud else []
    cells = cell_image(bgr, gs)
    f3 = f3_line_rects(bgr, gs, cfg, cells=cells) if cfg.f3 else []
    f3_fallback = False
    if cfg.f3 and not f3 and debug_screen is True:
        for s in cfg.f3_search_scales:  # the hinted GUI scale may be wrong: the overlay says which it is drawn at
            if s != gs and (found := f3_line_rects(bgr, s, cfg)):
                f3 = found
                notes.append(f"F3 lines found at GUI scale {s}, not the hinted {gs}")
                break
        else:
            f3, f3_fallback = f3_column_rects(w, h, gs, cfg), True
            notes.append("F3 overlay open but no line box at any GUI scale: both F3 column bands excluded")
    text = text_line_rects(bgr, gs, cfg, cells=cells) if cfg.text else []
    toasts = toast_rects(bgr, gs, cfg, cells=cells) if cfg.toasts else []
    panels = panel_rects(bgr, gs, cfg, cells=cells) if cfg.panels else []
    return GuiExclusion(
        gui_scale=gs, hud=tuple(hud), text=tuple(text), toasts=tuple(toasts), panels=tuple(panels), notes=tuple(notes), f3=tuple(f3), f3_fallback=f3_fallback
    )


__all__ = [
    "GuiExclusion",
    "GuiMaskConfig",
    "auto_gui_scale",
    "cell_image",
    "f3_column_rects",
    "f3_line_rects",
    "gui_exclusion",
    "hud_rects",
    "panel_rects",
    "text_cells",
    "text_line_rects",
    "toast_rects",
]
