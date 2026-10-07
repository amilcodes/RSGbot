"""Recipe book (``RecipeBookWidget``): open state, recipe buttons, page, tabs.

When open (wide mode) the book panel (``recipe_book.png`` 147 x 166) sits left of the
shifted container. Results are a 5 x 4 grid of 25 x 25 buttons: the frame sprite says
whether the recipe is craftable now (grey) or not (red), and whether it has several
variants (stacked frame); the output icon is drawn 4 units inside. Each recognised
button is published as ``recipe_book.recipe.<item>`` (the ids the knowledge goal graph
plans with), so a craft step can click it.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from rsg.core.observation import ScreenRect, ScreenType

from ..hud.context import FrameGeometry, HudGuiContext
from ..hud.icons import ICON, IconMatch
from ..hud.layout import SpriteRef
from ..hud.sprites import Interval, sample_area, sample_centres, sample_native, score
from ..text.font import DIGITS
from ..text.ink import InkMode, InkSpec
from .widgets import recipe_widget

TAB_COUNT: dict[ScreenType, int] = {ScreenType.INVENTORY: 5, ScreenType.CRAFTING_TABLE: 5, ScreenType.FURNACE: 4}


@dataclass(frozen=True)
class RecipeButton:
    index: int  # 0..19 on the current page
    item: str | None
    variant: str | None
    craftable: bool
    multiple: bool
    rect: ScreenRect
    match: IconMatch


@dataclass(frozen=True)
class RecipeBookRead:
    open: bool | None
    score: float
    buttons: tuple[RecipeButton, ...] = ()
    page: tuple[int, int] | None = None
    widgets: dict[str, ScreenRect] | None = None
    detail: str = ""


class RecipeBookReader:
    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        rb = ctx.gui.recipe_book
        self.panel = ctx.sheets.sprite(rb.panel)
        self.frames: list[tuple[SpriteRef, bool, bool, np.ndarray | None]] = [
            (rb.frame_craftable, True, False, ctx.sheets.sprite(rb.frame_craftable)),
            (rb.frame_uncraftable, False, False, ctx.sheets.sprite(rb.frame_uncraftable)),
            (rb.frame_craftable_multi, True, True, ctx.sheets.sprite(rb.frame_craftable_multi)),
            (rb.frame_uncraftable_multi, False, True, ctx.sheets.sprite(rb.frame_uncraftable_multi)),
        ]
        self._cache: OrderedDict[bytes, RecipeButton | None] = OrderedDict()

    @property
    def available(self) -> bool:
        return self.panel is not None and all(f[3] is not None for f in self.frames)

    def panel_score(self, g: FrameGeometry) -> float:
        assert self.panel is not None
        rb = self.ctx.gui.recipe_book
        bx, by = self.ctx.gui.recipe_book_origin(g.sw, g.sh)
        obs = sample_centres(g.pixels, bx, by, rb.width, rb.height, g.scale)
        iv = Interval.unknown(rb.height, rb.width).over(self.panel)
        mask = np.ones((rb.height, rb.width), bool)
        # dynamic parts: results grid, search field, filter toggle, page controls
        mask[rb.results_y - 2 : rb.results_y + rb.rows * rb.pitch + 2, rb.results_x - 2 : rb.results_x + rb.cols * rb.pitch + 2] = False
        sx, sy, sw_, sh_ = rb.search
        mask[sy - 1 : sy + sh_ + 1, sx - 1 : sx + sw_ + 1] = False
        fx, fy, fw, fh = rb.filter_toggle
        mask[fy : fy + fh, fx : fx + fw] = False
        mask[rb.next_page[1] - 2 :, :] = False
        return score(obs, iv, float(self.ctx.gui.style.tolerance), mask).agree

    def read(self, g: FrameGeometry, screen: ScreenType) -> RecipeBookRead:
        if not self.available:
            return RecipeBookRead(None, 0.0, detail="recipe book sprites unavailable")
        rb = self.ctx.gui.recipe_book
        if g.sw < rb.narrow_below:
            return RecipeBookRead(None, 0.0, detail="narrow recipe-book mode is not read")
        sc = self.panel_score(g)
        if sc < 0.85:
            return RecipeBookRead(False if sc < 0.5 else None, sc)
        bx, by = self.ctx.gui.recipe_book_origin(g.sw, g.sh)
        buttons: list[RecipeButton] = []
        widgets: dict[str, ScreenRect] = {}
        for k in range(rb.cols * rb.rows):
            x = bx + rb.results_x + rb.pitch * (k % rb.cols)
            y = by + rb.results_y + rb.pitch * (k // rb.cols)
            btn = self._button(g, k, x, y)
            if btn is None:
                continue
            buttons.append(btn)
            if btn.item is not None:
                wid = recipe_widget(btn.item)
                widgets.setdefault(wid, btn.rect)
        page = self._page(g, bx, by)
        for name, (dx, dy, w, h), ref in (("recipe_book.next_page", rb.next_page, rb.next_sprite), ("recipe_book.prev_page", rb.prev_page, rb.prev_sprite)):
            spr = self.ctx.sheets.sprite(ref)
            if spr is None:
                continue
            obs = sample_centres(g.pixels, bx + dx, by + dy, w, h, g.scale)
            if score(obs, Interval.unknown(h, w).over(spr), float(self.ctx.gui.style.tolerance)).agree >= 0.9:
                widgets[name] = g.rect(bx + dx, by + dy, w, h)
        tdx, tdy, tw, th, tp = rb.tabs
        for i in range(TAB_COUNT.get(screen, 0)):
            widgets[f"recipe_book.tab.{i}"] = g.rect(bx + tdx, by + tdy + tp * i, tw, th)
        fx, fy, fw, fh = rb.filter_toggle
        widgets["recipe_book.filter_craftable"] = g.rect(bx + fx, by + fy, fw, fh)
        sx, sy, sw_, sh_ = rb.search
        widgets["recipe_book.search"] = g.rect(bx + sx, by + sy, sw_, sh_)
        return RecipeBookRead(True, sc, tuple(buttons), page, widgets)

    def _button(self, g: FrameGeometry, k: int, x: int, y: int) -> RecipeButton | None:
        """One result button (cached by appearance: the book redraws the same pixels every frame)."""
        n = self.ctx.gui.recipe_book.button
        s = g.scale
        crop = g.pixels[y * s : (y + n) * s, x * s : (x + n) * s]
        key = hashlib.blake2b(np.ascontiguousarray(crop).tobytes() + bytes([s, k]), digest_size=16).digest() + f"{g.origin_px}:{x},{y}:v{self.ctx.library.version}".encode("ascii")
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        out = self._button_uncached(g, k, x, y)
        self._cache[key] = out
        if len(self._cache) > 512:
            self._cache.popitem(last=False)
        return out

    def _button_uncached(self, g: FrameGeometry, k: int, x: int, y: int) -> RecipeButton | None:
        rb = self.ctx.gui.recipe_book
        n = rb.button
        obs = sample_centres(g.pixels, x, y, n, n, g.scale)
        ins = rb.icon_inset
        mask = np.ones((n, n), bool)
        mask[ins - 2 : ins + ICON + 2, ins - 2 : ins + ICON + 2] = False
        best: tuple[float, int] = (0.0, -1)
        tol = float(self.ctx.gui.style.tolerance)
        for i, (_, _, _, spr) in enumerate(self.frames):
            assert spr is not None
            s = score(obs, Interval.unknown(n, n).over(spr), tol, mask).agree
            if s > best[0]:
                best = (s, i)
        if best[0] < 0.9:
            return None
        _, craftable, multiple, spr = self.frames[best[1]]
        assert spr is not None
        rect = g.rect(x, y, n, n)
        match = IconMatch("unknown")
        for off in ((ins, ins), (ins - 1, ins - 1)) if multiple else ((ins, ins),):
            under = Interval.unknown(n, n).over(spr).crop(off[0], off[1], ICON, ICON)
            if multiple:
                under = Interval.unknown(ICON, ICON)  # a second icon may show behind the front one
            centres = sample_centres(g.pixels, x + off[0], y + off[1], ICON, ICON, g.scale)
            area = sample_area(g.pixels, x + off[0], y + off[1], ICON, ICON, g.scale)
            nat = sample_native(g.pixels, x + off[0], y + off[1], ICON, ICON, g.scale)
            m = self.ctx.matcher.match(centres, area, under, native=nat)
            if m.state == "item":
                match = m
                break
        return RecipeButton(k, match.item if match.state == "item" else None, match.variant, craftable, multiple, rect, match)

    def _page(self, g: FrameGeometry, bx: int, by: int) -> tuple[int, int] | None:
        rb = self.ctx.gui.recipe_book
        cx, ty = rb.page_text
        line = self.ctx.reader.read_line(g.pixels, (bx + cx - 20) * g.scale, (by + ty) * g.scale, g.scale, n_cols=40, ink=InkSpec(mode=InkMode.MIN, threshold=200), charset=DIGITS + "/", exact_start=False, approximate=False)
        if line.text is None or not line.exact or "/" not in line.text:
            return None
        a, _, b = line.text.partition("/")
        if not (a.isdigit() and b.isdigit()):
            return None
        return int(a), int(b)
