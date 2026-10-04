"""HudSource: the HUD ObservationSource (channel HUD, provenance PIXEL_HUD).

No frame -> UNAVAILABLE. A frame without a verified hotbar (a screen is open, the HUD
is hidden, the view is occluded) -> UNKNOWN. Otherwise OK, or LOW_CONFIDENCE under the
calibrated confidence floor; individual fields that could not be read are None.

Until the HUD / GUI layout is a practice-mod validated calibration record
(:attr:`HudGuiCalibration.layout_validated`), every reading is capped at LOW_CONFIDENCE
and its detail says so: the world model and the supervisor can tell readings made with
unconfirmed default geometry from validated ones.
"""

from __future__ import annotations

from typing import Any

from rsg.core.observation import Frame, HudState, ObsChannel, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp

UNCALIBRATED_DETAIL = "uncalibrated layout: default geometry not validated on this machine (status capped at low_confidence)"

from .context import HudGuiContext
from .reader import HudParse, HudReader


class HudSource:
    """ObservationSource for :attr:`ObsChannel.HUD`."""

    channel = ObsChannel.HUD
    provenance = Provenance.PIXEL_HUD
    source_id = "perception.hud"

    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self.reader = HudReader(ctx)
        self.last_parse: HudParse | None = None

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        if frame is None:
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="no frame: this body has no frame source")
        return self.read_frame(frame, stamp)

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[HudState]:
        parse = self.reader.read(frame)
        self.last_parse = parse
        if not parse.visible:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail=parse.detail)
        conf = max(0.0, min(1.0, parse.confidence()))
        floor = self.ctx.calibration.policy.low_confidence_below
        status = ReadingStatus.OK if conf >= floor else ReadingStatus.LOW_CONFIDENCE
        detail = None
        if not self.ctx.hud_gui.layout_validated:
            status, detail = ReadingStatus.LOW_CONFIDENCE, UNCALIBRATED_DETAIL
        return Reading(value=parse.to_state(), status=status, confidence=conf, provenance=self.provenance, stamp=stamp, source=self.source_id, detail=detail)
