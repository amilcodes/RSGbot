"""Shared plumbing for the overlay ObservationSources.

:class:`OverlayContext` bundles what every overlay parser needs: the bitmap font and a
:class:`~rsg.perception.text.TextReader`, the language lexicon (subtitle / message
keys), the calibration record (layout, thresholds, limits) and optionally the fact
base. One context is shared by all sources of a body so glyph tables and decoders are
built once.

:class:`OverlaySource` implements the :class:`rsg.core.body.ObservationSource`
protocol: ``channel``, ``provenance = PIXEL_OVERLAY``, ``source_id`` and
``async read(frame, stamp) -> Reading``. No frame gives UNAVAILABLE; a frame where the
overlay is not visible or not trustworthy gives UNKNOWN; a parsed value gives OK, or
LOW_CONFIDENCE below the calibrated confidence floor. Parsers never invent values.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

import numpy as np

from rsg.core.assets import AssetSource
from rsg.core.config import ClientSettingsProfile
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ObsChannel, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp

from ..calibration.layout import OverlayLayout
from ..calibration.store import CalibrationMismatch, CalibrationRecord
from ..text.font import BitmapFont
from ..text.ink import auto_gui_scale
from ..text.lexicon import LangLexicon
from ..text.reader import TextReader


class OverlayContext:
    """Font, reader, lexicon, calibration and facts shared by the overlay sources."""

    def __init__(
        self,
        font: BitmapFont,
        calibration: CalibrationRecord | None = None,
        *,
        lexicon: LangLexicon | None = None,
        facts: FactBase | None = None,
        profile: ClientSettingsProfile | None = None,
    ) -> None:
        self.font = font
        self.reader = TextReader(font)
        self.calibration = calibration or CalibrationRecord.default(profile=profile)
        measured_with = self.calibration.glyph.font_fingerprint
        if measured_with is not None and measured_with != font.fingerprint:
            # geometry / thresholds measured under another font page (other jar, resource pack)
            raise CalibrationMismatch(
                f"calibration record {self.calibration.calibration_key!r} was measured with font {measured_with}, "
                f"but the current font is {font.fingerprint}; re-run probe_glyph_geometry and save a new record"
            )
        self.lexicon = lexicon
        self.facts = facts
        self.profile = profile

    @classmethod
    def from_assets(
        cls,
        assets: AssetSource,
        calibration: CalibrationRecord | None = None,
        *,
        facts: FactBase | None = None,
        profile: ClientSettingsProfile | None = None,
    ) -> "OverlayContext":
        """Font and language table from ``assets`` (the user's jar at run time)."""
        return cls(BitmapFont.from_assets(assets), calibration, lexicon=LangLexicon.from_assets(assets), facts=facts, profile=profile)

    @property
    def layout(self) -> OverlayLayout:
        return self.calibration.layout

    def game_pixels(self, frame: Frame | np.ndarray) -> np.ndarray:
        """The game image inside the captured frame (calibrated origin / size), as a view."""
        px = frame.pixels if isinstance(frame, Frame) else frame
        g = self.calibration.glyph
        x0, y0 = max(0, g.origin_x_px), max(0, g.origin_y_px)
        if g.content_size_px is not None:
            w, h = g.content_size_px
            return px[y0 : y0 + h, x0 : x0 + w]
        return px[y0:, x0:]

    def is_uniform(self, pixels: np.ndarray) -> bool:
        """True for a blank capture (all black, a single colour): nothing on it can be read,
        so "no overlay shown" must not be concluded from it."""
        pol = self.calibration.policy
        if pixels.size == 0:
            return True
        st = max(1, pol.uniform_frame_stride)
        sample = pixels[::st, ::st]
        return int(sample.max()) - int(sample.min()) < pol.uniform_frame_max_range

    def scale_for(self, frame: Frame | np.ndarray) -> int:
        """GUI scale: calibration override > frame.gui_scale > profile > the client's auto rule."""
        g = self.calibration.glyph
        if g.gui_scale:
            return int(g.gui_scale)
        if isinstance(frame, Frame) and frame.gui_scale:
            return int(frame.gui_scale)
        px = self.game_pixels(frame)
        h, w = px.shape[:2]
        if self.profile is not None and self.profile.gui_scale > 0:
            return min(int(self.profile.gui_scale), auto_gui_scale(w, h))
        return auto_gui_scale(w, h)


class OverlaySource(ABC):
    """Base class for the six overlay ObservationSources."""

    channel: ClassVar[ObsChannel]
    source_id: ClassVar[str]
    provenance: Provenance = Provenance.PIXEL_OVERLAY

    def __init__(self, ctx: OverlayContext) -> None:
        self.ctx = ctx

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        if frame is None:
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="no frame: this body has no frame source")
        return self.read_frame(frame, stamp)

    @abstractmethod
    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[Any]:
        """Parse one frame (synchronous; also used directly by benchmarks and probes)."""

    # -- reading constructors ---------------------------------------------------------------------------
    def ok(self, value: Any, stamp: Stamp, confidence: float = 1.0, detail: str | None = None) -> Reading[Any]:
        floor = self.ctx.calibration.policy.low_confidence_below
        status = ReadingStatus.OK if confidence >= floor else ReadingStatus.LOW_CONFIDENCE
        return Reading(value=value, status=status, confidence=max(0.0, min(1.0, confidence)), provenance=self.provenance, stamp=stamp, source=self.source_id, detail=detail)

    def unknown(self, stamp: Stamp, detail: str) -> Reading[Any]:
        return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail=detail)
