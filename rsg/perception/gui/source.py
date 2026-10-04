"""ScreenSource: the SCREEN ObservationSource (provenance PIXEL_GUI).

No frame -> UNAVAILABLE. Otherwise the classified :class:`~rsg.core.observation.ScreenState`
(``ScreenType.UNKNOWN`` is itself a reading: "no known screen recognised"), with status
LOW_CONFIDENCE under the calibrated floor, and capped at LOW_CONFIDENCE (with an
"uncalibrated layout" detail) until the layout is practice-mod validated.
"""

from __future__ import annotations

from typing import Any

from rsg.core.observation import Frame, ObsChannel, Reading, ReadingStatus, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp

from ..hud.source import UNCALIBRATED_DETAIL

from ..hud.context import HudGuiContext
from .screen import ScreenParse, ScreenReader


class ScreenSource:
    """ObservationSource for :attr:`ObsChannel.SCREEN`."""

    channel = ObsChannel.SCREEN
    provenance = Provenance.PIXEL_GUI
    source_id = "perception.gui.screen"

    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self.reader = ScreenReader(ctx)
        self.last_parse: ScreenParse | None = None

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        if frame is None:
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="no frame: this body has no frame source")
        return self.read_frame(frame, stamp)

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[ScreenState]:
        parse = self.reader.read(frame)
        self.last_parse = parse
        state = parse.to_state()
        conf = parse.confidence() if parse.screen is not ScreenType.UNKNOWN else 0.5
        floor = self.ctx.calibration.policy.low_confidence_below
        status = ReadingStatus.OK if conf >= floor else ReadingStatus.LOW_CONFIDENCE
        detail = f"menu={parse.menu}" if parse.menu and parse.menu != state.screen.value else None
        if not self.ctx.hud_gui.layout_validated:
            status = ReadingStatus.LOW_CONFIDENCE
            detail = UNCALIBRATED_DETAIL if detail is None else f"{detail}; {UNCALIBRATED_DETAIL}"
        return Reading(value=state, status=status, confidence=conf, provenance=self.provenance, stamp=stamp, source=self.source_id, detail=detail)
