"""Menu buttons: detection, label reading, namespaced widget ids, ``known_widgets()`` (clickable) and ``readable_widgets()``.

Vanilla buttons (``AbstractButtonWidget``) are drawn from the ``widgets.png`` button strip:
a rectangle with a one-unit black outline, 20 units tall, the label centred in white
with a shadow (``0xA0A0A0`` when the button is inactive). The button under the mouse
uses the hovered strip (``v = 86``), whose outline is *white* instead of black. Sliders
use the inactive strip as the track and a small handle, with the label centred the
same way.

:class:`ButtonFinder` finds every outlined rectangle of button height, black or white
(hovered) outline (splitting abutting buttons such as Difficulty and its lock; a
white-outlined box with a black interior is a text field, not a button), reads its label
with the bitmap font, and :func:`identify_buttons` maps each one to a widget id:

1. by label, through the language table (``"Save and Quit to Title"`` is
   ``menu.returnToMenu`` -> ``pause_menu.save_and_quit``), including ``Name: value``
   option labels (``options.generic_value`` and friends);
2. failing that, by position against the screen's fixed layout
   (:class:`~rsg.perception.gui.layouts.MenuLayout`), so a dangerous button is still
   named, and therefore refusable, when its label cannot be read.

Only *active* buttons are published as clickable widgets; inactive ones (the death
screen's first second, Open to LAN when unavailable) stay in the parse.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

import numpy as np

from rsg.core.input_policy import RULESET_DENIED_WIDGETS

from ..text.decode import segments
from ..text.ink import InkMode, InkSpec, sample_grid
from ..text.lexicon import LangLexicon, compile_template, normalise
from ..text.reader import LineRead, TextReader
from .layouts import LIST_OPTION_WIDGETS, ButtonStyle, GuiLayout, MenuLayout

VALUE_TEMPLATE_KEYS: tuple[str, ...] = ("options.generic_value", "options.percent_value", "options.percent_add_value", "options.pixel_value")


@dataclass(frozen=True)
class ButtonRead:
    """A detected button (GUI units) and its label."""

    x: int
    y: int
    w: int
    h: int
    label: str | None
    active: bool | None  # None when no label ink was found
    label_confidence: float = 0.0
    hovered: bool = False  # drawn with the hovered (white-outlined) strip: the mouse is over it

    @property
    def centre(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2


@dataclass(frozen=True)
class IdentifiedButton:
    widget: str
    button: ButtonRead
    by_label: bool  # identified from its text (False: from its position only)
    key: str | None = None  # language key of the label (or of the option name)
    value: str | None = None  # the value part of a "Name: value" label


def gui_grid_view(pixels: np.ndarray, scale: int) -> np.ndarray:
    """uint8 (sh, sw, 3) BGR view of the centre pixel of every GUI unit (strided, no copy).

    A cheaper contract than :func:`rsg.perception.fast.gui_grid` (no copy, no resample, no partial
    last row / column): for the GUI classifiers, which only read whole widgets."""
    off = scale // 2
    return pixels[off::scale, off::scale]


class ButtonFinder:
    def __init__(self, reader: TextReader, style: ButtonStyle) -> None:
        self.reader = reader
        self.style = style

    def find(self, pixels: np.ndarray, scale: int, *, region: tuple[int, int, int, int] | None = None) -> list[ButtonRead]:
        """Every outlined button rectangle (optionally inside ``region`` = x, y, w, h in GUI units),
        top to bottom, left to right. Hovered buttons (white outline) carry ``hovered=True``."""
        g = gui_grid_view(pixels, scale)
        c0, c1, c2 = g[..., 0], g[..., 1], g[..., 2]
        hi = np.maximum(np.maximum(c0, c1), c2)
        lo = np.minimum(np.minimum(c0, c1), c2)
        black = hi <= self.style.black_max
        white = lo >= self.style.hover_min
        out = self._scan(pixels, scale, black, hi, region, hovered=False)
        out += self._scan(pixels, scale, white, hi, region, hovered=True)
        out.sort(key=lambda b: (b.y, b.x))
        return out

    def _scan(self, pixels: np.ndarray, scale: int, edge: np.ndarray, hi: np.ndarray, region: tuple[int, int, int, int] | None, *, hovered: bool) -> list[ButtonRead]:
        sh, sw = edge.shape[:2]
        H = self.style.height
        x0r, y0r, wr, hr = region if region is not None else (0, 0, sw, sh)
        x0r, y0r = max(0, x0r), max(0, y0r)
        x1r = min(sw, x0r + wr)
        y_end = min(sh - H + 1, y0r + hr)
        if y_end <= y0r or x1r - x0r < self.style.min_width:
            return []
        # a button's top and bottom outlines run over its full width; its middle row is mostly not
        # outline (dark scenery is black on all three rows and is dropped here, vectorised)
        top = edge[y0r:y_end, x0r:x1r]
        both = top & edge[y0r + H - 1 : y_end + H - 1, x0r:x1r]
        open_mid = ~edge[y0r + H // 2 : y_end + H // 2, x0r:x1r]
        rows = np.flatnonzero((both & open_mid).sum(axis=1) >= self.style.min_width // 2)
        out: list[ButtonRead] = []
        for r in rows:
            y = int(r) + y0r
            padded = np.concatenate([[False], both[r], [False]])
            d = np.diff(padded.astype(np.int8))
            starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
            keep = (ends - starts) >= self.style.min_width
            if not keep.any():
                continue
            cum = np.concatenate([[0], np.cumsum(open_mid[r])])
            for s, e in zip(starts[keep], ends[keep]):
                if (cum[e - 2] - cum[s + 2]) < 0.5 * (e - s - 4):
                    continue  # the middle row is mostly outline colour: a filled area, not a button
                xa, xb = x0r + int(s), x0r + int(e)  # [xa, xb)
                for bx0, bx1 in self._boxes(edge, xa, xb, y, H):
                    if hovered and self._dark_inside(hi, bx0, y, bx1 - bx0, H):
                        continue  # a focused text field (white frame, black inside), not a button
                    b = self._read(pixels, scale, bx0, y, bx1 - bx0, H)
                    out.append(replace(b, hovered=True) if hovered else b)
        return out

    def _dark_inside(self, hi: np.ndarray, x: int, y: int, w: int, h: int) -> bool:
        inner = hi[y + 2 : y + h - 2, x + 2 : x + w - 2]
        return inner.size == 0 or float((inner <= self.style.black_max).mean()) > 0.5

    def _boxes(self, black: np.ndarray, xa: int, xb: int, y: int, H: int) -> list[tuple[int, int]]:
        bottom = black[y + H - 1, xa:xb]
        if bottom.mean() < 0.95:
            return []
        cols = black[y : y + H, xa:xb].mean(axis=0)
        if cols[0] < 0.85 or cols[-1] < 0.85:
            return []
        mid = black[y + H // 2, xa + 2 : xb - 2]
        if mid.size == 0 or mid.mean() > 0.5:
            return []
        if y > 0 and black[y - 1, xa:xb].mean() > 0.9:
            return []  # part of a larger black area, not a top outline
        # split abutting buttons at interior full-height black columns
        full = np.flatnonzero(cols >= 0.85)
        boxes: list[tuple[int, int]] = []
        start = xa
        i = 0
        while i < len(full):
            c = int(full[i])
            if c == 0:
                i += 1
                continue
            # a pair of black columns (right edge of one, left edge of the next) or the final edge
            if c == len(cols) - 1:
                boxes.append((start, xa + c + 1))
                break
            nxt = int(full[i + 1]) if i + 1 < len(full) else None
            if nxt == c + 1:
                boxes.append((start, xa + c + 1))
                start = xa + c + 1
                i += 2
                continue
            i += 1
        return [b for b in boxes if b[1] - b[0] >= self.style.min_width]

    def _read(self, pixels: np.ndarray, scale: int, x: int, y: int, w: int, h: int) -> ButtonRead:
        top = y + self.style.label_dy
        for ink, active in ((self.style.active_ink, True), (self.style.inactive_ink, False)):
            line = self._centred(pixels, scale, x, top, w, ink)
            if line is None:
                continue
            if line.text is not None:
                return ButtonRead(x, y, w, h, line.text, active, line.confidence)
            return ButtonRead(x, y, w, h, None, active, 0.0)
        return ButtonRead(x, y, w, h, None, None, 0.0)

    def _centred(self, pixels: np.ndarray, scale: int, x: int, top: int, w: int, ink: int) -> LineRead | None:
        """None when no ink; a LineRead (text None if undecodable) otherwise."""
        inner0, inner1 = x + 3, x + w - 3
        n = inner1 - inner0
        if n <= 0:
            return None
        spec = InkSpec(mode=InkMode.MIN, threshold=ink)
        sample = sample_grid(pixels, inner0 * scale, top * scale, n, scale, spec)
        if not sample.codes.any():
            return None
        dec = self.reader.decoder(None)
        spans = segments(sample.codes, 3 * dec.space_advance + 1)
        s0, e0 = spans[0][0], spans[-1][1]
        line = self.reader.decode_span(sample, max(0, s0 - dec.max_leading_blank), min(n, e0 + dec.max_advance), mode=InkMode.MIN, approximate=False, free_gaps=False, stats=False)
        if line.text is None or not line.exact:
            return LineRead(None, 0.0, False, (), line.x_px, line.y_px, scale, 0, 0)
        width = self.reader.font.text_width(line.text)
        expected = (x + w // 2 - width // 2) - inner0
        if abs(line.start_col - expected) > 1:
            return LineRead(None, 0.0, False, (), line.x_px, line.y_px, scale, 0, 0)
        return line


def read_centred_title(pixels: np.ndarray, scale: int, reader: TextReader, sw: int, y: int, *, ink: int = 240, max_segments: int = 24) -> str | None:
    """A centred pure-white line at GUI row ``y`` (screen titles), exact or None.

    The ink level sits above the F3 text grey (0xE0E0E0), and only groups of segments
    centred on the screen are decoded, so overlay text and scenery beside the title
    are ignored.
    """
    spec = InkSpec(mode=InkMode.MIN, threshold=ink)
    sample = sample_grid(pixels, 0, y * scale, sw, scale, spec)
    if not sample.codes.any():
        return None
    dec = reader.decoder(None)
    spans = segments(sample.codes, dec.space_advance + 1)
    if len(spans) > max_segments:
        return None
    mid = sw / 2.0
    for i in range(len(spans)):
        for j in range(i, len(spans)):
            s0, e0 = spans[i][0], spans[j][1]
            if s0 > mid or e0 < mid:
                continue
            c0, c1 = max(0, s0 - dec.max_leading_blank), min(sw, e0 + dec.max_advance)
            line = reader.decode_span(sample, c0, c1, mode=InkMode.MIN, approximate=False, free_gaps=False, stats=False)
            if line.text is None or not line.exact or line.alternatives:
                continue
            w = reader.font.text_width(line.text)
            if abs(line.start_col - (sw // 2 - w // 2)) <= 1:
                return line.text
    return None


# -- identification ------------------------------------------------------------------------------------------------


def split_value_label(label: str, lexicon: LangLexicon | None) -> tuple[str, str] | None:
    """``"Name: value"`` -> (name, value) via the option label templates of the language table."""
    if lexicon is not None:
        for key in VALUE_TEMPLATE_KEYS:
            tmpl = lexicon.get(key)
            if not tmpl:
                continue
            t = compile_template(key, tmpl)
            m = t.pattern.match(normalise(label))
            if m is None or len(t.arg_order) < 2:
                continue
            args = {idx: m.group(gi) for gi, idx in enumerate(t.arg_order, start=1)}
            if 1 in args and 2 in args:
                value = args[2]
                if key == "options.percent_value":
                    value = value + "%"
                elif key == "options.percent_add_value":
                    value = "+" + value + "%"
                return args[1], value
    if ": " in label:
        name, _, value = label.partition(": ")
        return name, value
    return None


def identify_buttons(menu: MenuLayout, buttons: Iterable[ButtonRead], lexicon: LangLexicon | None, sw: int, sh: int, *, tolerance: int = 1) -> list[IdentifiedButton]:
    out: list[IdentifiedButton] = []
    expected = [(b, GuiLayout.button_rect(b, sw, sh)) for b in menu.buttons]
    list_map = LIST_OPTION_WIDGETS.get(menu.menu, {})
    used: set[str] = set()
    for btn in buttons:
        found: IdentifiedButton | None = None
        if btn.label and lexicon is not None:
            keys = set(lexicon.keys_for_text(btn.label))
            for mb, _ in expected:
                if mb.label_key and not mb.value_label and mb.label_key in keys:
                    found = IdentifiedButton(mb.widget, btn, True, mb.label_key)
                    break
            if found is None:
                parts = split_value_label(btn.label, lexicon)
                if parts is not None:
                    name, value = parts
                    # "Allow Cheats: OFF": some option names carry the colon in the table ("Allow Cheats:")
                    nkeys = set(lexicon.keys_for_text(name)) | set(lexicon.keys_for_text(name + ":"))
                    for mb, _ in expected:
                        if mb.value_label and mb.label_key in nkeys:
                            found = IdentifiedButton(mb.widget, btn, True, mb.label_key, value)
                            break
                    if found is None:
                        for k in sorted(nkeys):
                            if k in list_map:
                                found = IdentifiedButton(list_map[k], btn, True, k, value)
                                break
            if found is None:
                for k in sorted(keys):
                    if k in list_map:
                        found = IdentifiedButton(list_map[k], btn, True, k)
                        break
        if found is None:
            for mb, (ex, ey, ew, eh) in expected:
                if abs(btn.x - ex) <= tolerance and abs(btn.y - ey) <= tolerance and abs(btn.w - ew) <= tolerance:
                    value = None
                    if btn.label and mb.value_label:
                        parts = split_value_label(btn.label, lexicon)
                        value = parts[1] if parts else None
                    found = IdentifiedButton(mb.widget, btn, False, mb.label_key, value)
                    break
        if found is not None and found.widget not in used:
            used.add(found.widget)
            out.append(found)
    return out


# -- known widgets -------------------------------------------------------------------------------------------------

RECIPE_PREFIX = "recipe_book.recipe."
SLOT_PREFIX = "slot."
CONTAINER_WIDGETS: frozenset[str] = frozenset(
    {
        "inventory.recipe_book_toggle",
        "recipe_book.next_page",
        "recipe_book.prev_page",
        "recipe_book.filter_craftable",
        "recipe_book.search",
        "screen.neutral",
        *(f"recipe_book.tab.{i}" for i in range(6)),
    }
)
MAX_CONTAINER_SLOTS = 90


def recipe_widget(item: str) -> str:
    """``minecraft:iron_pickaxe`` -> ``recipe_book.recipe.iron_pickaxe`` (the knowledge goal graph's ids)."""
    return RECIPE_PREFIX + (item.split(":", 1)[1] if ":" in item else item)


NAVIGATION_WIDGETS: frozenset[str] = frozenset(
    {
        # the settings-verification walk (rsg.perception.gui.settings_check.settings_plan)
        "title.options",
        "pause_menu.options",
        "options.video",
        "video_settings.done",
        "options.controls",
        "controls.mouse_settings",
        "mouse_settings.done",
        "controls.done",
        "options.sounds",
        "sound.done",
        "options.accessibility",
        "accessibility.done",
        "options.done",
    }
)
"""Navigation and Done buttons of the settings walk: they open or close screens, never change a setting."""

CLICKABLE_MENU_WIDGETS: frozenset[str] = NAVIGATION_WIDGETS | frozenset(
    {
        "pause_menu.back_to_game",
        "death.respawn",
        "title.singleplayer",
        "options.fov",  # the FOV-30 eye-alignment procedure sets FOV through this slider
        # ``options.fov.<value>``: a click on the FOV slider at the position of that value
        # (rsg.perception.gui.sliders; the pixel actuator resolves it inside ``options.fov``)
        *(f"options.fov.{v}" for v in range(30, 111)),
    }
)
"""Menu widgets the agent may click. Everything else on a menu screen is refused by the input
policy as an unknown widget: option buttons (GUI scale, fullscreen, render distance, mouse
settings, chat, skins ...), Reset Keys, Language, Realms. They change what perception and the
settings verification are keyed on, or reach online services."""


def known_widgets(layout: GuiLayout | None = None, recipe_items: Iterable[str] = ()) -> frozenset[str]:
    """The *clickable* allowlist for :meth:`rsg.core.input_policy.InputPolicy.check_widget`.

    On menu screens the input policy refuses every widget id not in this set, so it holds
    only what the agent needs to click: container slots, the neutral area, the recipe book,
    :data:`CLICKABLE_MENU_WIDGETS` and the ruleset-denied ids (which the policy refuses
    before the allowlist is consulted, so listing them is harmless and lets diagnostics name
    them). Option buttons are *readable* (:func:`readable_widgets`), not clickable.
    """
    ids: set[str] = set(CONTAINER_WIDGETS) | set(CLICKABLE_MENU_WIDGETS)
    ids.update(f"{SLOT_PREFIX}{i}" for i in range(MAX_CONTAINER_SLOTS))
    ids.update(recipe_widget(i) for i in recipe_items)
    ids.update(readable_widgets(layout) & RULESET_DENIED_WIDGETS)
    return frozenset(ids)


def readable_widgets(layout: GuiLayout | None = None, recipe_items: Iterable[str] = ()) -> frozenset[str]:
    """Every widget id this module can name in a parse (menu buttons, list options, slots, recipe
    book): what :class:`~rsg.perception.gui.settings_check.SettingsChecker` reads and what
    diagnostics can refer to. Being readable never makes a widget clickable."""
    lay = layout or GuiLayout()
    ids: set[str] = set(CONTAINER_WIDGETS)
    for m in lay.menus:
        ids.update(b.widget for b in m.buttons)
    for mp in LIST_OPTION_WIDGETS.values():
        ids.update(mp.values())
    ids.update(f"{SLOT_PREFIX}{i}" for i in range(MAX_CONTAINER_SLOTS))
    ids.update(recipe_widget(i) for i in recipe_items)
    return frozenset(ids)


def denied_known_widgets(layout: GuiLayout | None = None) -> frozenset[str]:
    """The nameable widgets the ruleset input policy refuses (for diagnostics and tests)."""
    return readable_widgets(layout) & RULESET_DENIED_WIDGETS


SETTINGS_MUTATING_WIDGETS_NOT_DENIED: frozenset[str] = frozenset(
    {"title.language", "title.realms", "video_settings.fullscreen", "controls.reset_keys"}
)
"""Ids the core ruleset list does not deny yet (core change request in the module notes); they
are kept out of :func:`known_widgets`, so the policy refuses them as unknown on menu screens."""
