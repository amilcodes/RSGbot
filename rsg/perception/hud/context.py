"""Shared state of the HUD and GUI readers.

One :class:`HudGuiContext` is built per body and shared by
:class:`~rsg.perception.hud.source.HudSource` and
:class:`~rsg.perception.gui.source.ScreenSource`, so the sprite sheets, icon templates
and text decoders are built once. It wraps the overlay context of M03
(:class:`rsg.perception.overlay.OverlayContext`) for the font, the language table and
the capture geometry (GUI scale and origin offsets from the overlay calibration record).
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np

from rsg.core.config import ClientSettingsProfile
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ScreenRect

from ..calibration.geometry import undim
from ..calibration.store import CalibrationRecord
from ..overlay.base import OverlayContext
from ..overlay.geometry import FrameView, GeometryState, frame_key
from ..overlay.geometry import FrameGeometry as OverlayGeometry
from ..text.font import BitmapFont
from ..text.ink import auto_gui_scale, scaled_size
from ..text.lexicon import LangLexicon
from ..text.reader import TextReader
from ..gui.layouts import GuiLayout
from ..gui.widgets import ButtonFinder, ButtonRead, read_centred_title
from .calibration import HudGuiCalibration
from .counts import CountReader
from .icons import IconLibrary, IconMatcher, ItemSpec, vocabulary_from_facts
from .indicators import read_hotbar_frame
from .layout import HudLayout
from .slots import SlotReader
from .sprites import SpriteSheets
from .textures import TextureSource


@dataclass(frozen=True)
class HudFrame:
    """The game image inside a captured frame (its pixels) and its GUI scaling.

    Named apart from :class:`rsg.perception.overlay.geometry.FrameGeometry` (where the game image
    sits: origin, size, scale) and :class:`rsg.commander.compile.FrameGeometry` (the frame the model
    saw: size, facing, FOV, marks); this one carries the pixels the HUD / GUI readers sample."""

    pixels: np.ndarray  # BGR view of the game image
    scale: int
    sw: int  # scaled width (GUI units)
    sh: int
    origin_px: tuple[int, int]  # game image top-left inside the frame (pixels)

    def rect(self, x: int, y: int, w: int, h: int) -> ScreenRect:
        """A GUI-unit rectangle in frame pixels (what the actuator clicks)."""
        ox, oy = self.origin_px
        return ScreenRect(x=ox + x * self.scale, y=oy + y * self.scale, w=w * self.scale, h=h * self.scale)


FrameGeometry = HudFrame
"""Old name of :class:`HudFrame`, kept for one wave (cleanup A2-3); removed in wave B."""


class HudGuiContext:
    """Font, language table, textures, layouts and icon templates for HUD and GUI perception."""

    def __init__(
        self,
        font: BitmapFont,
        textures: TextureSource,
        *,
        lexicon: LangLexicon | None = None,
        calibration: CalibrationRecord | None = None,
        hud_gui: HudGuiCalibration | None = None,
        library: IconLibrary | None = None,
        facts: FactBase | None = None,
        profile: ClientSettingsProfile | None = None,
        vocabulary: Iterable[ItemSpec] | None = None,
        geometry: GeometryState | None = None,
    ) -> None:
        self.overlay = OverlayContext(font, calibration, lexicon=lexicon, facts=facts, profile=profile, geometry=geometry)
        self.textures = textures
        self.hud_gui = hud_gui or HudGuiCalibration.default(profile=profile)
        self.facts = facts
        self.sheets = SpriteSheets(textures)
        vocab = list(vocabulary) if vocabulary is not None else vocabulary_from_facts(facts)
        self.library = library if library is not None else IconLibrary.from_textures(textures, vocab, projection=self.hud_gui.block_projection)
        tol = self.hud.tolerances
        self.matcher = IconMatcher(
            self.library,
            tol_flat=tol.item_flat,
            tol_block=tol.item_block,
            accept_flat=tol.accept_flat,
            accept_block=tol.accept_block,
            accept_empty=tol.accept_empty,
            margin=tol.margin,
            min_opaque=tol.min_opaque_pixels,
            tol_background=tol.background,
            tight_residual=tol.tight_residual,
            glint_rgb_max=tol.glint_rgb_max,
            empty_dark_margin=tol.empty_dark_margin,
            empty_dark_fraction=tol.empty_dark_fraction,
            empty_dark_confidence=tol.empty_dark_confidence,
            tol_native=tol.item_block_native,
            accept_native=tol.accept_block_native,
        )
        self.counts = CountReader(font, facts=facts)
        self.slots = SlotReader(self.matcher, self.counts, highlight_alpha=self.gui.highlight_alpha)
        self._probe_calls: dict[tuple[str, int, int], int] = {}
        self.button_finder = ButtonFinder(self.reader, self.gui.buttons)
        self._buttons_memo: OrderedDict[tuple[Any, ...], list[ButtonRead]] = OrderedDict()
        # the hotbar re-validates the shared capture geometry on frames without F3, and the menu
        # widgets (a language-keyed title, labelled buttons) on frames without F3 or a hotbar
        # (title screen, world list, a death screen with F3 closed)
        self.overlay.geometry_state.register("hotbar", self._validate_hotbar)
        self.overlay.geometry_state.register("gui", self._validate_gui)

    # -- accessors ----------------------------------------------------------------------------------------------
    @property
    def font(self) -> BitmapFont:
        return self.overlay.font

    @property
    def reader(self) -> TextReader:
        return self.overlay.reader

    @property
    def lexicon(self) -> LangLexicon | None:
        return self.overlay.lexicon

    @property
    def profile(self) -> ClientSettingsProfile | None:
        return self.overlay.profile

    @property
    def calibration(self) -> CalibrationRecord:
        return self.overlay.calibration

    @property
    def hud(self) -> HudLayout:
        return self.hud_gui.hud

    @property
    def gui(self) -> GuiLayout:
        return self.hud_gui.gui

    def geometry(self, frame: Frame | np.ndarray, *, scale: int | None = None) -> HudFrame:
        """The game image and its GUI scale.

        Origin, size and scale are the frame's shared geometry decision
        (:meth:`~rsg.perception.overlay.base.OverlayContext.geometry_for`: calibration record, or a
        cached measurement re-validated on this frame by the F3 first line, the hotbar or a menu's
        widgets, or the
        title-bar / profile / "Auto" fallback). The overlay sources of the same body share that
        decision, so HUD, screen, F3 and chat readers never disagree about the scale. ``scale``
        overrides the scale (probing).
        """
        px_all = frame.pixels if isinstance(frame, Frame) else frame
        og = self.overlay.geometry_for(frame)
        px = px_all[og.y : og.y + og.h, og.x : og.x + og.w]
        h, w = px.shape[:2]
        if scale is None:
            scale = og.scale
        sw, sh = scaled_size(w, h, scale)
        return HudFrame(px, scale, sw, sh, (og.x, og.y))

    def _validate_hotbar(self, view: FrameView, geo: OverlayGeometry) -> bool:
        """The hotbar sprite verifies at ``geo`` (plain, or through a menu's dim)."""
        if self.sheets.sprite(self.hud.hotbar.sprite) is None:
            return False
        game = view.game(geo)
        h, w = game.shape[:2]
        s = geo.scale
        sw, sh = scaled_size(w, h, s)
        if read_hotbar_frame(game, sw, sh, s, self.sheets, self.hud).visible:
            return True
        if not self.calibration.policy.read_through_menu_dim or not self.overlay.dim_on(view, geo):
            return False
        # only the hotbar rows (and the selection frame's overhang) are un-dimmed: the layout is
        # bottom-anchored, so a band cut at a GUI-row boundary keeps every hotbar coordinate
        k = max(0, sh - (self.hud.hotbar.bottom + 2))
        y0 = k * s
        band = undim(game[y0:], self.overlay.layout.pause_dim, full_height=h, row0=y0)
        return read_hotbar_frame(band, sw, sh - k, s, self.sheets, self.hud).visible

    # -- menu widgets ----------------------------------------------------------------------------------------
    BUTTONS_MEMO = 8

    def find_buttons(self, pixels: np.ndarray, scale: int) -> list[ButtonRead]:
        """Every vanilla button on the game image ``pixels`` at ``scale`` (memoised for the last few
        frames: the geometry validator and the screen classifier look at the same frame)."""
        key = (*frame_key(pixels), scale)
        hit = self._buttons_memo.get(key)
        if hit is not None:
            self._buttons_memo.move_to_end(key)
            return list(hit)
        found = self.button_finder.find(pixels, scale)
        self._buttons_memo[key] = found
        while len(self._buttons_memo) > self.BUTTONS_MEMO:
            self._buttons_memo.popitem(last=False)
        return list(found)

    def known_label(self, label: str | None) -> bool:
        """A button label that is a value of the language table (``Name: value`` labels by their name)."""
        if not label:
            return False
        lex = self.lexicon
        if lex is None:
            return True
        if lex.keys_for_text(label):
            return True
        name, sep, _ = label.partition(": ")
        return bool(sep) and bool(lex.keys_for_text(name) or lex.keys_for_text(name + ":"))

    MIN_LABELLED_BUTTONS = 2

    def menu_evidence(self, pixels: np.ndarray, scale: int) -> str | None:
        """Positive, scale-specific evidence of a menu on the game image at ``scale``:
        ``"title"`` (a menu's language-keyed title centred at its title row) or ``"buttons"`` (at
        least two 20-unit buttons whose labels decode exactly to language values). None otherwise.

        Both are bit-exact at one scale only: at another scale the button outline is not 20 units
        tall and the glyphs do not decode.
        """
        h, w = pixels.shape[:2]
        sw, sh = scaled_size(w, h, scale)
        if sw < 100 or sh < 60:
            return None
        lex = self.lexicon
        if lex is not None:
            by_row: dict[int, set[str]] = {}
            for m in self.gui.menus:
                if m.title_key is not None and m.title_y is not None:
                    by_row.setdefault(m.title_y, set()).add(m.title_key)
            for y, keys in sorted(by_row.items()):
                t = read_centred_title(pixels, scale, self.reader, sw, y)
                if t and keys & set(lex.keys_for_text(t)):
                    return "title"
        labelled = sum(1 for b in self.find_buttons(pixels, scale) if self.known_label(b.label))
        return "buttons" if labelled >= self.MIN_LABELLED_BUTTONS else None

    def _validate_gui(self, view: FrameView, geo: OverlayGeometry) -> bool:
        """A menu (language-keyed title or labelled buttons) verifies at ``geo``."""
        k = ("gui", geo.x, geo.y, geo.w, geo.h, geo.scale)
        v = view.memo.get(k)
        if v is None:
            v = self.menu_evidence(view.game(geo), geo.scale) is not None
            view.memo[k] = v
        return bool(v)

    @property
    def scale_pinned(self) -> bool:
        """True when a calibration record fixes the GUI scale (no frame evidence may change it)."""
        return bool(self.calibration.glyph.gui_scale)

    def candidate_scales(self, w: int, h: int) -> list[int]:
        """Every GUI scale the client can use for a ``w`` x ``h`` game image (auto .. 1)."""
        return list(range(auto_gui_scale(w, h), 0, -1))

    def note_detected_scale(self, w: int, h: int, scale: int, source: str = "hotbar") -> None:
        """A GUI scale verified (hotbar, menu title) for this game-image size: it becomes the shared
        geometry decision, for this frame's remaining readers and the following frames."""
        if self.scale_pinned:
            return
        self.overlay.geometry_state.adopt_game_scale(w, h, scale, source)

    def detected_scale(self, w: int, h: int) -> int | None:
        """The GUI scale the shared geometry holds for this game-image size (None: not measured)."""
        st = self.overlay.geometry_state
        for geo in st.measured.values():
            if (geo.w, geo.h) == (w, h):
                return geo.scale
        return st.by_game.get((w, h))

    def declared_scale(self, frame: Frame | np.ndarray, w: int, h: int) -> int:
        """The scale the frame / profile declare for a ``w`` x ``h`` game image (no measurement)."""
        return self.overlay.declared_scale(frame, w, h)

    SCALE_PROBE_INTERVAL = 10
    """Frames between GUI-scale probes for one reader while nothing verifies at the current scale."""

    def scale_probe_due(self, reader: str, w: int, h: int) -> bool:
        """Whether ``reader`` may probe other GUI scales for a ``w`` x ``h`` image now.

        False when a calibration record pins the scale. Otherwise True on the first request and then
        every :attr:`SCALE_PROBE_INTERVAL`-th request: a menu or a hidden HUD keeps the hotbar from
        verifying for many frames, and probing all scales each frame would cost more than the read
        itself; a GUI-scale change in the options screen is picked up within that many frames.
        """
        if self.scale_pinned:
            return False
        key = (reader, w, h)
        n = self._probe_calls.get(key, 0)
        self._probe_calls[key] = n + 1
        return n % self.SCALE_PROBE_INTERVAL == 0

    def reset_scale_probe(self, reader: str, w: int, h: int) -> None:
        """The current scale verified: the next failure may probe at once."""
        self._probe_calls.pop((reader, w, h), None)

    def lang(self, key: str) -> str | None:
        return None if self.lexicon is None else self.lexicon.get(key)
