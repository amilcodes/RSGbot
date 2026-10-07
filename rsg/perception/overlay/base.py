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
from dataclasses import replace
from typing import Any, ClassVar

import numpy as np

from rsg.core.assets import AssetSource
from rsg.core.config import ClientSettingsProfile
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ObsChannel, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp

from ..calibration.geometry import detect_title_bar, dim_present, undim
from ..calibration.layout import OverlayLayout
from ..calibration.probe import F3FirstLine, probe_glyph_geometry
from ..calibration.store import CalibrationMismatch, CalibrationRecord
from ..text.font import BitmapFont
from ..text.ink import auto_gui_scale
from ..text.lexicon import LangLexicon
from ..text.reader import TextReader
from .geometry import FrameGeometry, FrameView, GeometryState, frame_key


PROBE_RETRY_FRAMES = GeometryState.PROBE_RETRY_FRAMES
"""Unverified frames of one size between full geometry probes (about 2 s at 20 Hz)."""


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
        geometry: GeometryState | None = None,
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
        self.geometry_state = geometry if geometry is not None else GeometryState()
        self.first_line = F3FirstLine(font, self.reader, self.layout.f3)
        self.geometry_state.register("f3", self._validate_f3)
        self._dim: tuple[object, bool, np.ndarray | None] = (None, False, None)

    @classmethod
    def from_assets(
        cls,
        assets: AssetSource,
        calibration: CalibrationRecord | None = None,
        *,
        facts: FactBase | None = None,
        profile: ClientSettingsProfile | None = None,
        geometry: GeometryState | None = None,
    ) -> "OverlayContext":
        """Font and language table from ``assets`` (the user's jar at run time)."""
        return cls(BitmapFont.from_assets(assets), calibration, lexicon=LangLexicon.from_assets(assets), facts=facts, profile=profile, geometry=geometry)

    @property
    def layout(self) -> OverlayLayout:
        return self.calibration.layout

    # -- geometry ---------------------------------------------------------------------------------------
    def geometry_for(self, frame: Frame | np.ndarray) -> FrameGeometry:
        """Where the game image is in ``frame`` and at which GUI scale it is drawn.

        Decided once per frame (the first reader to ask decides; every overlay, HUD and GUI
        reader sharing this context's :class:`~rsg.perception.overlay.geometry.GeometryState`
        reuses the decision):

        1. a calibration record that pins ``glyph.gui_scale``: used as is;
        2. the geometry cached for this frame size, **re-validated on this frame**: the F3 first
           line decodes exactly at it, or (registered by the HUD context) the hotbar verifies at
           it, plain or through a menu's dim. Both are bit-exact and cost about a millisecond;
        3. when nothing verifies it: the other candidate scales at the cached origin (a GUI-scale
           change; the one scale a validator accepts is adopted, none or several keep the cache),
           and a full :func:`probe_glyph_geometry` (title bar, origin search, menu dim). Both run
           on the first unverified frame and then every ``SCAN_INTERVAL`` / ``PROBE_RETRY_FRAMES``
           unverified frames of that size (F3 closed and the HUD hidden: title screen, F1);
        4. no measurement yet: the full probe, else the fallback (calibrated origin or detected
           window title bar; scale from ``frame.gui_scale`` / the profile / the client's "Auto"
           rule over the game image) with the scan of the other scales.

        Measurement beats the *declared* scale (``frame.gui_scale`` is the shell's copy of the
        profile, which can disagree with the running client, e.g. profile 2 vs "Auto" = 7).
        """
        px = frame.pixels if isinstance(frame, Frame) else frame
        h, w = px.shape[:2]
        if self.calibration.glyph.gui_scale:
            return self._pinned(w, h)
        st = self.geometry_state
        key = frame_key(px)
        hit = st.decided(key)
        if hit is not None:
            return hit
        geo, info = self._decide(frame, px)
        st.remember(key, geo, **info)
        return geo

    def _decide(self, frame: Frame | np.ndarray, px: np.ndarray) -> tuple[FrameGeometry, dict[str, object]]:
        st = self.geometry_state
        h, w = px.shape[:2]
        size = (w, h)
        view = FrameView(px)
        cached = st.measured.get(size)
        if cached is not None:
            who = st.verify(view, cached)
            if who is not None:
                st.verified(size)
                return cached, {"verified_by": who, "probed": False}
            base = cached
            decl = self.declared_scale(frame, cached.w, cached.h)
            if st.declared_at.get(size) not in (None, decl) and decl != cached.scale:
                # the declared scale changed since the measurement (the shell re-read the options):
                # until a cue verifies a scale, the new declaration beats the old measurement
                base = replace(cached, scale=decl, source="fallback")
        else:
            base = self._fallback(frame)
            pending = st.by_game.get((base.w, base.h))
            if pending is not None:
                base = replace(base, scale=pending, source="hotbar")
            who = st.verify(view, base)
            if who is not None:
                found = replace(base, source=self._source_of(who))
                st.adopt(size, found, self.declared_scale(frame, base.w, base.h))
                return found, {"verified_by": who, "probed": False}
        scan_due = st.due(size, st.SCAN_INTERVAL)
        probe_due = st.due(size, st.PROBE_RETRY_FRAMES)
        st.unverified(size)
        if cached is None and probe_due:
            found = self.probe(frame)
            if found is not None:
                return found, {"verified_by": "f3", "probed": True}
        if scan_due:
            found = st.scan(view, base, self.candidate_scales(base.w, base.h), self._source_of)
            if found is not None:
                st.adopt(size, found, self.declared_scale(frame, base.w, base.h))
                return found, {"verified_by": found.source, "probed": False}
        if cached is not None and probe_due:
            found = self.probe(frame)
            if found is not None:
                return found, {"verified_by": "f3", "probed": True}
        return base, {"verified_by": None, "probed": probe_due}

    @staticmethod
    def _source_of(validator: str) -> str:
        return "probe" if validator == "f3" else validator

    @staticmethod
    def candidate_scales(w: int, h: int) -> list[int]:
        """Every GUI scale the client can use for a ``w`` x ``h`` game image (auto .. 1)."""
        return list(range(auto_gui_scale(w, h), 0, -1))

    def _validate_f3(self, view: FrameView, geo: FrameGeometry) -> bool:
        """The F3 first line decodes exactly at ``geo`` (plain, or through a menu's dim)."""
        game = view.game(geo)
        if self.first_line.at(game, 0, 0, geo.scale):
            return True
        if not self.calibration.policy.read_through_menu_dim or not self.dim_on(view, geo):
            return False
        top = min(game.shape[0], self.first_line.top_rows(geo.scale))
        return self.first_line.at(undim(game[:top], self.layout.pause_dim, full_height=game.shape[0]), 0, 0, geo.scale)

    def dim_on(self, view: FrameView, geo: FrameGeometry) -> bool:
        """Whether the game image at ``geo``'s origin shows a menu's dim (memoised per frame and origin)."""
        k = ("dim", geo.x, geo.y, geo.w, geo.h)
        v = view.memo.get(k)
        if v is None:
            v = dim_present(view.game(geo), self.layout.pause_dim)
            view.memo[k] = v
        return bool(v)

    def probe(self, frame: Frame | np.ndarray) -> FrameGeometry | None:
        """Measure the geometry on this frame now (F3 first line); caches and returns it, or None."""
        px = frame.pixels if isinstance(frame, Frame) else frame
        h, w = px.shape[:2]
        if self.calibration.glyph.gui_scale:
            return self._pinned(w, h)
        pinned_origin = self._origin_pinned()
        g = self.calibration.glyph
        sub = px[g.origin_y_px :, g.origin_x_px :] if pinned_origin else px
        found = probe_glyph_geometry(sub, self.font, layout=self.layout.f3, chrome=not pinned_origin, dim=self.layout.pause_dim, check=self.first_line)
        if found is None or found.gui_scale is None:
            return None
        ox = found.origin_x_px + (g.origin_x_px if pinned_origin else 0)
        oy = found.origin_y_px + (g.origin_y_px if pinned_origin else 0)
        cw, ch = g.content_size_px if g.content_size_px is not None else (w - ox, h - oy)
        geo = FrameGeometry(ox, oy, cw, ch, int(found.gui_scale), "probe")
        self.geometry_state.adopt((w, h), geo, self.declared_scale(frame, cw, ch))
        return geo

    def reprobe(self, frame: Frame | np.ndarray) -> FrameGeometry | None:
        """Re-measure after a read failed at this frame's geometry (window or GUI scale changed).

        Only when this frame's geometry was not verified and the decision did not already probe
        it (the probe is throttled while it keeps failing, e.g. F3 closed). Returns the new
        geometry only when it differs from the frame's decision, and makes it this frame's
        decision for the readers that follow.
        """
        px = frame.pixels if isinstance(frame, Frame) else frame
        if self.calibration.glyph.gui_scale:
            return None
        st = self.geometry_state
        key = frame_key(px)
        old = self.geometry_for(frame)
        info = st.frame_info(key) or {}
        if info.get("verified_by") is not None or info.get("probed"):
            return None
        found = self.probe(frame)
        st.remember(key, found or old, verified_by="f3" if found is not None else None, probed=True)
        if found is None or found == old:
            return None
        return found

    def forget_geometry(self) -> None:
        """Drop measured geometries (the window or GUI scale changed)."""
        self.geometry_state.forget()

    def adopt_scale(self, frame: Frame | np.ndarray, scale: int, source: str) -> FrameGeometry:
        """Make ``scale`` (verified by another cue, e.g. the hotbar) the geometry of this frame size."""
        px = frame.pixels if isinstance(frame, Frame) else frame
        h, w = px.shape[:2]
        geo = replace(self.geometry_for(frame), scale=int(scale), source=source)
        if self.calibration.glyph.gui_scale:
            return self._pinned(w, h)
        self.geometry_state.adopt((w, h), geo, self.declared_scale(frame, geo.w, geo.h))
        self.geometry_state.remember(frame_key(px), geo, verified_by=source, probed=False)
        return geo

    def declared_scale(self, frame: Frame | np.ndarray, cw: int, ch: int) -> int:
        """The scale the frame / profile declare for a ``cw`` x ``ch`` game image (no measurement)."""
        if isinstance(frame, Frame) and frame.gui_scale:
            return int(frame.gui_scale)
        if self.profile is not None and self.profile.gui_scale > 0:
            return min(int(self.profile.gui_scale), auto_gui_scale(cw, ch))
        return auto_gui_scale(cw, ch)

    def _origin_pinned(self) -> bool:
        g = self.calibration.glyph
        return (g.origin_x_px, g.origin_y_px) != (0, 0) or g.content_size_px is not None

    def _pinned(self, w: int, h: int) -> FrameGeometry:
        g = self.calibration.glyph
        x0, y0 = max(0, g.origin_x_px), max(0, g.origin_y_px)
        cw, ch = g.content_size_px if g.content_size_px is not None else (w - x0, h - y0)
        return FrameGeometry(x0, y0, cw, ch, int(g.gui_scale or 1), "calibration")

    def _fallback(self, frame: Frame | np.ndarray) -> FrameGeometry:
        px = frame.pixels if isinstance(frame, Frame) else frame
        h, w = px.shape[:2]
        g = self.calibration.glyph
        if self._origin_pinned():
            x0, y0 = max(0, g.origin_x_px), max(0, g.origin_y_px)
        else:
            x0, y0 = 0, detect_title_bar(px)
        cw, ch = g.content_size_px if g.content_size_px is not None else (w - x0, h - y0)
        return FrameGeometry(x0, y0, cw, ch, self.declared_scale(frame, cw, ch), "fallback")

    def game_pixels(self, frame: Frame | np.ndarray) -> np.ndarray:
        """The game image inside the captured frame (see :meth:`geometry_for`), as a view."""
        px = frame.pixels if isinstance(frame, Frame) else frame
        geo = self.geometry_for(frame)
        return px[geo.y : geo.y + geo.h, geo.x : geo.x + geo.w]

    # -- the menu dim ------------------------------------------------------------------------------------
    def is_dimmed(self, frame: Frame | np.ndarray) -> bool:
        """True when a menu's gradient covers the game image (cached for the last frame).

        Only a *permission* to retry a failed read on :meth:`undimmed_pixels`: sources read
        the plain pixels first, because a dark scene can pass the test too.
        """
        if not self.calibration.policy.read_through_menu_dim:
            return False
        return self._dim_cache(frame)[0]

    def undimmed_pixels(self, frame: Frame | np.ndarray) -> np.ndarray | None:
        """The game image with the menu gradient inverted, or None when no dim is present."""
        if not self.calibration.policy.read_through_menu_dim:
            return None
        dimmed, px = self._dim_cache(frame)
        if not dimmed:
            return None
        if px is None:
            px = undim(self.game_pixels(frame), self.layout.pause_dim)
            self._dim = (self._dim[0], True, px)
        return px

    def _dim_cache(self, frame: Frame | np.ndarray) -> tuple[bool, np.ndarray | None]:
        raw = frame.pixels if isinstance(frame, Frame) else frame
        key = (frame_key(raw), self.geometry_for(frame))
        if self._dim[0] != key:
            self._dim = (key, dim_present(self.game_pixels(frame), self.layout.pause_dim), None)
        return self._dim[1], self._dim[2]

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
        """GUI scale of the game image in ``frame`` (see :meth:`geometry_for`)."""
        return self.geometry_for(frame).scale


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
