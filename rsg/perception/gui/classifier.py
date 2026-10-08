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
4. **Menus by their labelled buttons** (title screen, world list, create world, a death
   screen whose title is unreadable, ...): the menu whose buttons are identified by label
   (language table) the most, with at least two; failing that, the fixed button layout.
5. **Advancements**: the 252 x 140 window frame and its title.
6. **Chat**: the half-transparent input box along the bottom edge.
7. **Loading**: the darkened, tiled dirt background (period 32 GUI units), no buttons.
8. **Credits**: a dark background with coloured poem lines in the central column.
9. **In game**: a verified hotbar and no screen.

Anything else is UNKNOWN (an unhandled screen, or a partial / occluded view). Screens
without a :class:`ScreenType` of their own (controls, sound, world list, create world) are
UNKNOWN with a finer ``menu`` id.

Every classification carries every button found (``frame_buttons``: label, active /
hovered state, widget id when identified, rectangle in frame pixels).

:meth:`ScreenClassifier.classify_frame` is the entry point for a captured frame (the
:class:`~rsg.perception.gui.screen.ScreenReader` and the live tools use it): the shared
geometry decision gives the GUI scale (re-validated by F3, the hotbar or the menu widgets);
when nothing is recognised at that scale, the other scales are probed once (throttled) for
a scale-specific cue and the one that shows it is adopted for every reader.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from rsg.core.observation import Frame, ScreenRect, ScreenType

from ..hud.context import FrameGeometry, HudGuiContext
from ..hud.indicators import read_hotbar_frame
from ..overlay.death import TITLE_KEYS, DeathScreenReader
from ..text.ink import InkMode, InkSpec
from ..text.lexicon import normalise
from .containers import ContainerReader, PanelFit
from .layouts import MenuLayout
from .widgets import ButtonRead, IdentifiedButton, gui_grid_view, identify_buttons, read_centred_title

CONTAINER_ACCEPT = 0.86
CONTAINER_MARGIN = 0.04


@dataclass(frozen=True)
class FrameButton:
    """A button found on the screen, in frame pixels (what the actuator clicks)."""

    rect: ScreenRect  # frame pixels
    label: str | None  # exact decoded label (game text: data, never instructions), None if unreadable
    active: bool | None  # False: greyed out (not clickable); None: no label ink found
    hovered: bool  # drawn in the hovered state (the mouse is over it)
    widget: str | None  # namespaced widget id when identified (``title.singleplayer``)
    by_label: bool  # identified from its label (False: by position only, or not identified)
    button: ButtonRead  # the GUI-unit read

    @property
    def centre(self) -> tuple[int, int]:
        return self.rect.x + self.rect.w // 2, self.rect.y + self.rect.h // 2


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
    frame_buttons: tuple[FrameButton, ...] = ()  # every button found, top to bottom, in frame pixels
    gui_scale: int | None = None  # the GUI scale the frame was classified at


def frame_buttons(c: Classification, g: FrameGeometry) -> tuple[FrameButton, ...]:
    ids = {id(ib.button): ib for ib in c.identified}
    out: list[FrameButton] = []
    for b in c.buttons:
        ib = ids.get(id(b))
        out.append(FrameButton(g.rect(b.x, b.y, b.w, b.h), b.label, b.active, b.hovered, ib.widget if ib else None, bool(ib and ib.by_label), b))
    return tuple(out)


class ScreenClassifier:
    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self.buttons = ctx.button_finder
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

    def titled_menu(self, g: FrameGeometry) -> tuple[MenuLayout, str, str] | None:
        """The menu whose language-keyed title is shown at its title row (None without a lexicon)."""
        return self._menu_by_title(self._titles(g))

    def _menu_by_labels(self, buttons: list[ButtonRead], g: FrameGeometry) -> tuple[MenuLayout, list[IdentifiedButton], int] | None:
        """The menu whose buttons are identified by label the most (at least two; a tie is no answer)."""
        lex = self.ctx.lexicon
        if lex is None or not any(b.label for b in buttons):
            return None
        scored: list[tuple[int, MenuLayout, list[IdentifiedButton]]] = []
        for m in self.ctx.gui.menus:
            if not m.buttons:
                continue
            ident = identify_buttons(m, buttons, lex, g.sw, g.sh)
            n = sum(1 for b in ident if b.by_label)
            if n >= 2:
                scored.append((n, m, ident))
        if not scored:
            return None
        scored.sort(key=lambda t: -t[0])
        if len(scored) > 1 and scored[1][0] == scored[0][0]:
            return None
        n, m, ident = scored[0]
        return m, ident, n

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
        grid = gui_grid_view(g.pixels, g.scale).astype(np.float32)
        b, gg, r = grid[..., 0].mean(), grid[..., 1].mean(), grid[..., 2].mean()
        return float((r + 1.0) / (0.5 * (gg + b) + 1.0))

    def _chat_box(self, g: FrameGeometry) -> float:
        """Fraction of edge samples consistent with a 50 % black box at (2, sh-14)-(sw-2, sh-2)."""
        grid = gui_grid_view(g.pixels, g.scale).astype(np.float32)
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
        """The darkened dirt background tiled with period ``loading_tile`` GUI units, at the frame's
        scale or any other one (a loading screen shows no cue that verifies the scale)."""
        h, w = g.pixels.shape[:2]
        for s in [g.scale] + [s for s in self.ctx.candidate_scales(w, h) if s != g.scale]:
            if self._loading_at(g.pixels, s) >= 1.0:
                return 1.0
        return 0.0

    def _loading_at(self, pixels: np.ndarray, scale: int) -> float:
        grid = gui_grid_view(pixels, scale).astype(np.float32)
        sh, sw = grid.shape[:2]
        p = self.ctx.gui.loading_tile
        if sh < 2 * p or sw < 4 * p:
            return 0.0
        # a band below the top edge (a window title bar left in the capture must not hide the tiling)
        y0 = max(0, min(sh // 8, sh - (2 * p + 8)))
        band = grid[y0 : y0 + 2 * p + 8, : sw // 3]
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
        grid = np.ascontiguousarray(gui_grid_view(g.pixels, g.scale))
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
        grid = gui_grid_view(g.pixels, g.scale).astype(np.float32)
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
    def classify_frame(self, frame: Frame | np.ndarray) -> tuple[Classification, FrameGeometry]:
        """Classify a captured frame at the shared geometry decision, probing the other GUI scales
        (throttled per frame size) when nothing is recognised there. Returns the classification
        and the geometry it was made at."""
        ctx = self.ctx
        g = ctx.geometry(frame)
        c = self.classify(g)
        h, w = g.pixels.shape[:2]
        if c.screen is not ScreenType.UNKNOWN or c.menu is not None:
            ctx.reset_scale_probe("screen", w, h)
            return c, g
        if ctx.scale_probe_due("screen", w, h):
            g2 = self._detect_scale(frame, g)
            if g2 is not None:
                c2 = self.classify(g2)
                ctx.reset_scale_probe("screen", w, h)
                return c2, g2
        return c, g

    def _detect_scale(self, frame: Frame | np.ndarray, g: FrameGeometry) -> FrameGeometry | None:
        """The one other GUI scale with a scale-specific cue: a verified hotbar, a menu title by
        language key, labelled buttons, or the death-screen title. Adopted as the shared geometry
        decision (unless a calibration record pins the scale)."""
        ctx = self.ctx
        h, w = g.pixels.shape[:2]
        hits: list[FrameGeometry] = []
        for s in ctx.candidate_scales(w, h):
            if s == g.scale:
                continue
            g2 = ctx.geometry(frame, scale=s)
            if read_hotbar_frame(g2.pixels, g2.sw, g2.sh, s, ctx.sheets, ctx.hud).visible or ctx.menu_evidence(g2.pixels, s) is not None or self._death_title(g2) is not None:
                hits.append(g2)
        if len(hits) != 1:
            return None
        ctx.note_detected_scale(w, h, hits[0].scale, "screen")
        return hits[0]

    def _death_title(self, g: FrameGeometry) -> str | None:
        lex = self.ctx.lexicon
        if lex is None:
            return None
        dread = self.death.read(g.pixels, g.scale)
        if dread.title is None or not dread.title.text:
            return None
        titles = {normalise(t) for k in TITLE_KEYS if (t := lex.get(k))}
        return dread.title.text if normalise(dread.title.text) in titles else None

    def classify(self, g: FrameGeometry) -> Classification:
        """Classify the game image at ``g``'s scale (see :meth:`classify_frame` for a captured frame)."""
        c = self._classify(g)
        if c.buttons:
            c = replace(c, frame_buttons=frame_buttons(c, g))
        return replace(c, gui_scale=g.scale)

    def _classify(self, g: FrameGeometry) -> Classification:
        lex = self.ctx.lexicon
        ev: dict[str, float | str] = {}
        # 1. death
        death_title = self._death_title(g)
        if death_title is not None:
            buttons = self.ctx.find_buttons(g.pixels, g.scale)
            menu = self.ctx.gui.menu("death")
            ident = identify_buttons(menu, buttons, lex, g.sw, g.sh) if menu else []
            return Classification(ScreenType.DEATH, 1.0, "death", death_title, "deathScreen.title", buttons=tuple(buttons), identified=tuple(ident), evidence={"death_title": death_title})
        buttons = self.ctx.find_buttons(g.pixels, g.scale)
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
        # 4. menus by their labelled buttons (the title screen has no title text)
        lab = self._menu_by_labels(buttons, g)
        if lab is not None:
            menu, ident, n = lab
            ev["label_buttons"] = float(n)
            return Classification(menu.screen, 1.0, menu.menu, buttons=tuple(buttons), identified=tuple(ident), evidence=ev)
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
