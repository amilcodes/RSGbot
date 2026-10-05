"""Screen classifier: which :class:`~rsg.core.observation.ScreenType` a frame shows.

Evidence is taken in a fixed order, strongest first, and every decision records why:

1. **Death**: the death-screen title (M03 ``DeathScreenReader``) matches a
   ``deathScreen.title*`` language value; without a language table, the red gradient
   plus the two death-screen buttons.
2. **Menus with titles** (pause menu, F3+Esc pause, options, video settings, and the
   controls / mouse / sound screens that :class:`ScreenType` folds into UNKNOWN): the
   centred white title at the screen's title row matches the menu's language key;
   without a language table, the fixed button layout (most expected buttons present).
3. **Containers**: the panel model fits one layout at one origin clearly better than
   the rest (:meth:`~rsg.perception.gui.containers.ContainerReader.locate`).
4. **Title screen**: its button stack (labels or geometry).
5. **Advancements**: the 252 x 140 window frame and its title.
6. **Chat**: the half-transparent input box along the bottom edge.
7. **Loading**: the darkened, tiled dirt background (period 32 GUI units), no buttons.
8. **Credits**: a dark background with coloured poem lines in the central column.
9. **In game**: a verified hotbar and no screen.

Anything else is UNKNOWN (an unhandled screen, or a partial / occluded view).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from rsg.core.observation import ScreenType

from ..hud.context import FrameGeometry, HudGuiContext
from ..hud.indicators import read_hotbar_frame
from ..overlay.death import TITLE_KEYS, DeathScreenReader
from ..text.ink import InkMode, InkSpec
from ..text.lexicon import normalise
from .containers import ContainerReader, PanelFit
from .layouts import MenuLayout
from .widgets import ButtonFinder, ButtonRead, IdentifiedButton, gui_grid, identify_buttons, read_centred_title

CONTAINER_ACCEPT = 0.86
CONTAINER_MARGIN = 0.04


@dataclass(frozen=True)
class Classification:
    screen: ScreenType
    confidence: float
    menu: str | None = None  # finer menu id (controls, mouse_settings, sound ...) for menu screens
    title: str | None = None
    title_key: str | None = None
    fit: PanelFit | None = None
    buttons: tuple[ButtonRead, ...] = ()
    identified: tuple[IdentifiedButton, ...] = ()
    evidence: dict[str, float | str] = field(default_factory=dict)


class ScreenClassifier:
    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self.buttons = ButtonFinder(ctx.reader, ctx.gui.buttons)
        self.containers = ContainerReader(ctx)
        self.death = DeathScreenReader(ctx.reader, ctx.overlay.layout.death)

    # -- helpers ---------------------------------------------------------------------------------------------
    def _titles(self, g: FrameGeometry) -> dict[int, str]:
        """Centred white titles at every menu title row."""
        rows = sorted({m.title_y for m in self.ctx.gui.menus if m.title_y is not None})
        out: dict[int, str] = {}
        for y in rows:
            t = read_centred_title(g.pixels, g.scale, self.ctx.reader, g.sw, y)
            if t:
                out[y] = t
        return out

    def _menu_by_title(self, titles: dict[int, str]) -> tuple[MenuLayout, str, str] | None:
        lex = self.ctx.lexicon
        if lex is None:
            return None
        for m in self.ctx.gui.menus:
            if m.title_key is None or m.title_y is None or m.title_y not in titles:
                continue
            text = titles[m.title_y]
            if m.title_key in lex.keys_for_text(text):
                return m, text, m.title_key
        return None

    def _menu_by_geometry(self, buttons: list[ButtonRead], g: FrameGeometry) -> tuple[MenuLayout, float] | None:
        """The menu whose fixed buttons explain the most detected buttons (at least 75 % of its own)."""
        best: tuple[MenuLayout, float, int] | None = None
        for m in self.ctx.gui.menus:
            fixed = [b for b in m.buttons if b.w >= 98]
            if len(fixed) < 2:
                continue
            hits = 0
            for b in fixed:
                ex, ey, ew, _ = self.ctx.gui.button_rect(b, g.sw, g.sh)
                if any(abs(r.x - ex) <= 1 and abs(r.y - ey) <= 1 and abs(r.w - ew) <= 1 for r in buttons):
                    hits += 1
            frac = hits / len(fixed)
            if frac < 0.75:
                continue
            if m.menu == "death" and self._death_tint(g) < 1.3:
                continue  # the death buttons without the red tint are something else
            if best is None or (hits, frac) > (best[2], best[1]):
                best = (m, frac, hits)
        return None if best is None else (best[0], best[1])

    def _death_tint(self, g: FrameGeometry) -> float:
        grid = gui_grid(g.pixels, g.scale).astype(np.float32)
        b, gg, r = grid[..., 0].mean(), grid[..., 1].mean(), grid[..., 2].mean()
        return float((r + 1.0) / (0.5 * (gg + b) + 1.0))

    def _chat_box(self, g: FrameGeometry) -> float:
        """Fraction of edge samples consistent with a 50 % black box at (2, sh-14)-(sw-2, sh-2)."""
        grid = gui_grid(g.pixels, g.scale).astype(np.float32)
        sh, sw = grid.shape[:2]
        if sh < 20 or sw < 20:
            return 0.0
        a = self.ctx.gui.chat_box_alpha
        inside = grid[sh - 13 : sh - 3, 2:4].mean(axis=1)  # just inside the left edge
        outside = grid[sh - 13 : sh - 3, 0:2].mean(axis=1)
        top_in = grid[sh - 14, 8 : sw - 8 : 7]
        top_out = grid[sh - 15, 8 : sw - 8 : 7]
        pairs_in = np.concatenate([inside, top_in])
        pairs_out = np.concatenate([outside, top_out])
        bright = pairs_out.max(axis=-1) >= 40
        if bright.sum() < 6:
            return 0.0
        pred = pairs_out * (1 - a)
        ok = (np.abs(pairs_in - pred).max(axis=-1) <= 14) & bright
        return float(ok.sum() / bright.sum())

    def _loading(self, g: FrameGeometry) -> float:
        grid = gui_grid(g.pixels, g.scale).astype(np.float32)
        sh, sw = grid.shape[:2]
        p = self.ctx.gui.loading_tile
        if sh < 2 * p or sw < 4 * p:
            return 0.0
        band = grid[: min(sh, 2 * p + 8), : sw // 3]
        if band.mean() / 255.0 > self.ctx.gui.loading_dark_max:
            return 0.0
        d_p = np.abs(band[:, p:] - band[:, :-p]).mean()
        d_h = np.abs(band[:, p // 2 :] - band[:, : -(p // 2)]).mean()
        v_p = np.abs(band[p:, :] - band[:-p, :]).mean()
        if d_h < 2.0:
            return 0.0  # flat colour, not a texture
        periodic = (d_p < 0.35 * d_h) and (v_p < 0.35 * d_h)
        return 1.0 if periodic else 0.0

    def _credits(self, g: FrameGeometry) -> float:
        grid = np.ascontiguousarray(gui_grid(g.pixels, g.scale))
        sh, sw = grid.shape[:2]
        x0, x1 = max(0, sw // 2 - 128), min(sw, sw // 2 + 128)
        hsv = cv2.cvtColor(grid[:, x0:x1], cv2.COLOR_BGR2HSV)
        hh, ss, vv = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
        coloured = (ss >= 150) & (vv >= 120) & (hh >= 55) & (hh <= 95)  # green .. aqua text
        rows = np.flatnonzero(coloured.sum(axis=1) >= 3)
        dark = float(grid.mean()) / 255.0 < 0.3
        if not dark or rows.size == 0:
            return 0.0
        bands = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
        return 1.0 if len(bands) >= 3 else 0.0

    def _advancements(self, g: FrameGeometry) -> tuple[float, str | None]:
        ww, wh = self.ctx.gui.advancements_window
        x, y = (g.sw - ww) // 2, (g.sh - wh) // 2
        if x < 0 or y < 0:
            return 0.0, None
        grid = gui_grid(g.pixels, g.scale).astype(np.float32)
        panel = np.asarray(self.ctx.gui.style.panel, np.float32)
        tol = self.ctx.gui.style.tolerance
        top = grid[y + 2, x + 4 : x + ww - 4]
        side = grid[y + 18 : y + wh - 4, x + 2]
        ok = np.concatenate([(np.abs(top - panel[::-1]).max(axis=-1) <= tol), (np.abs(side - panel[::-1]).max(axis=-1) <= tol)])
        frac = float(ok.mean())
        title = None
        if frac >= 0.85:
            inv = 255 - g.pixels
            line = self.ctx.reader.read_line(inv, (x + 8) * g.scale, (y + 6) * g.scale, g.scale, n_cols=ww - 16, ink=InkSpec(mode=InkMode.MIN, threshold=128), approximate=False)
            if line.text is not None and line.exact:
                title = line.text
        return frac, title

    # -- classification ---------------------------------------------------------------------------------------
    def classify(self, g: FrameGeometry) -> Classification:
        lex = self.ctx.lexicon
        ev: dict[str, float | str] = {}
        # 1. death
        dread = self.death.read(g.pixels, g.scale)
        if dread.title is not None and dread.title.text and lex is not None:
            titles = {normalise(t) for k in TITLE_KEYS if (t := lex.get(k))}
            if normalise(dread.title.text) in titles:
                buttons = self.buttons.find(g.pixels, g.scale)
                menu = self.ctx.gui.menu("death")
                ident = identify_buttons(menu, buttons, lex, g.sw, g.sh) if menu else []
                return Classification(ScreenType.DEATH, 1.0, "death", dread.title.text, "deathScreen.title", buttons=tuple(buttons), identified=tuple(ident), evidence={"death_title": dread.title.text})
        buttons = self.buttons.find(g.pixels, g.scale)
        ev["buttons"] = float(len(buttons))
        # 2. titled menus
        titles = self._titles(g)
        hit = self._menu_by_title(titles)
        if hit is not None:
            menu, text, key = hit
            ident = identify_buttons(menu, buttons, lex, g.sw, g.sh)
            ev["title"] = text
            return Classification(menu.screen, 1.0, menu.menu, text, key, buttons=tuple(buttons), identified=tuple(ident), evidence=ev)
        # 3. containers
        fits = self.containers.locate(g.pixels, g.sw, g.sh, g.scale)
        if fits:
            best = fits[0]
            rival = next((f for f in fits[1:] if f.layout.screen is not best.layout.screen), None)
            ev["container_score"] = best.score
            ev["container_rival"] = rival.score if rival else 0.0
            if best.score >= CONTAINER_ACCEPT and (rival is None or best.score - rival.score >= CONTAINER_MARGIN):
                return Classification(best.layout.screen, float(best.score), best.layout.screen.value, fit=best, evidence=ev)
        # 4. title screen (no title text: recognised by its labelled buttons)
        title_menu = self.ctx.gui.menu("title")
        if title_menu is not None and lex is not None and buttons:
            ident = identify_buttons(title_menu, buttons, lex, g.sw, g.sh)
            if sum(1 for b in ident if b.by_label) >= 2:
                ev["title_buttons"] = float(len(ident))
                return Classification(ScreenType.TITLE, 1.0, "title", buttons=tuple(buttons), identified=tuple(ident), evidence=ev)
        # menus by geometry (no language table, or an unreadable title)
        geo = self._menu_by_geometry(buttons, g)
        if geo is not None:
            menu, frac = geo
            ident = identify_buttons(menu, buttons, lex, g.sw, g.sh)
            ev["menu_geometry"] = frac
            return Classification(menu.screen, 0.7 * frac, menu.menu, buttons=tuple(buttons), identified=tuple(ident), evidence=ev)
        # 5. advancements
        adv, adv_title = self._advancements(g)
        if adv >= 0.85:
            ok_title = adv_title is not None and lex is not None and "gui.advancements" in lex.keys_for_text(adv_title)
            if ok_title or lex is None:
                ev["advancements_frame"] = adv
                return Classification(ScreenType.ADVANCEMENTS, 1.0 if ok_title else 0.6, "advancements", adv_title, "gui.advancements" if ok_title else None, evidence=ev)
        # 6. chat
        chat = self._chat_box(g)
        ev["chat_box"] = chat
        if chat >= 0.8:
            return Classification(ScreenType.CHAT, chat, "chat", evidence=ev)
        hud = self.ctx.hud
        hb = read_hotbar_frame(g.pixels, g.sw, g.sh, g.scale, self.ctx.sheets, hud)
        ev["hotbar"] = hb.score
        if not hb.visible and not buttons:
            # 7. loading / 8. credits
            if self._credits(g) >= 1.0:
                return Classification(ScreenType.CREDITS, 0.7, "credits", evidence=ev)
            if self._loading(g) >= 1.0:
                return Classification(ScreenType.LOADING, 0.8, "loading", evidence=ev)
        # 9. in game
        if hb.visible:
            return Classification(ScreenType.IN_GAME, float(hb.score), "in_game", evidence=ev)
        return Classification(ScreenType.UNKNOWN, 0.0, None, buttons=tuple(buttons), evidence=ev)
