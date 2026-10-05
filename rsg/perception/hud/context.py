"""Shared state of the HUD and GUI readers.

One :class:`HudGuiContext` is built per body and shared by
:class:`~rsg.perception.hud.source.HudSource` and
:class:`~rsg.perception.gui.source.ScreenSource`, so the sprite sheets, icon templates
and text decoders are built once. It wraps the overlay context of M03
(:class:`rsg.perception.overlay.OverlayContext`) for the font, the language table and
the capture geometry (GUI scale and origin offsets from the overlay calibration record).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np

from rsg.core.config import ClientSettingsProfile
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ScreenRect

from ..calibration.store import CalibrationRecord
from ..overlay.base import OverlayContext
from ..text.font import BitmapFont
from ..text.ink import scaled_size
from ..text.lexicon import LangLexicon
from ..text.reader import TextReader
from ..gui.layouts import GuiLayout
from .calibration import HudGuiCalibration
from .counts import CountReader
from .icons import IconLibrary, IconMatcher, ItemSpec, vocabulary_from_facts
from .layout import HudLayout
from .slots import SlotReader
from .sprites import SpriteSheets
from .textures import TextureSource


@dataclass(frozen=True)
class FrameGeometry:
    """The game image inside a captured frame and its GUI scaling."""

    pixels: np.ndarray  # BGR view of the game image
    scale: int
    sw: int  # scaled width (GUI units)
    sh: int
    origin_px: tuple[int, int]  # game image top-left inside the frame (pixels)

    def rect(self, x: int, y: int, w: int, h: int) -> ScreenRect:
        """A GUI-unit rectangle in frame pixels (what the actuator clicks)."""
        ox, oy = self.origin_px
        return ScreenRect(x=ox + x * self.scale, y=oy + y * self.scale, w=w * self.scale, h=h * self.scale)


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
    ) -> None:
        self.overlay = OverlayContext(font, calibration, lexicon=lexicon, facts=facts, profile=profile)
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
        )
        self.counts = CountReader(font, facts=facts)
        self.slots = SlotReader(self.matcher, self.counts, highlight_alpha=self.gui.highlight_alpha)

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

    def geometry(self, frame: Frame | np.ndarray) -> FrameGeometry:
        px = self.overlay.game_pixels(frame)
        scale = self.overlay.scale_for(frame)
        h, w = px.shape[:2]
        sw, sh = scaled_size(w, h, scale)
        g = self.calibration.glyph
        return FrameGeometry(px, scale, sw, sh, (max(0, g.origin_x_px), max(0, g.origin_y_px)))

    def lang(self, key: str) -> str | None:
        return None if self.lexicon is None else self.lexicon.get(key)
