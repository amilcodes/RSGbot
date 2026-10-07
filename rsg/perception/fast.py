"""The motor fast path: F3, HUD and death readings from a GUI-resolution image in a few milliseconds.

Micro-bench T1 (2026-10-06, requests.md 14:58): every walking cycle captured a full Retina frame
and ran every perception source on it (p50 185 ms: detections 107, hazards 19, eye 16, screen 15,
HUD 13, F3 12), so each cycle stopped and started the player. A walk needs fresh F3 (position,
facing, targeted block), the HUD vitals and the hotbar every cycle; the scene, hazards and vision
can come from a slower parallel read (:meth:`rsg.bodies.pixel.body.PixelBody.capture_motor`).

Everything the F3 overlay, the HUD and the death screen draw sits on the GUI grid: at GUI scale
``s`` each GUI pixel is an ``s`` x ``s`` block of identical framebuffer pixels (text, sprites and
the F3 boxes; the boxes are translucent but still uniform per block). Sampling every block's centre
(:func:`gui_grid`, or the practice mod's ``frame.get {scale: s, resample: "nearest"}``) gives the
same picture at GUI resolution, and the ordinary readers decode it at scale 1 exactly as they decode
the full frame. Measured on the 79 saved live T1 frames (2880x1744, GUI 3): 77 identical F3 / HUD /
death readings; in the other 2 (snowy mountain, bright scene under the XYZ line) the fast read lost
the XYZ line (UNKNOWN, never a different value), so :meth:`PixelBody.capture_motor` falls back to a
full read when the fast F3 has no position or facing. Cost p50 10.2 ms (p90 13.2) for F3 + HUD +
death plus 1.5 ms for :func:`gui_grid` on a full frame (none for a mod frame already reduced),
against 17.3 ms (p90 20.8) for the same three readers on the full frame. Block means (``resample=
"box"``) agree less often (73 of 79) and cost 2.9 ms to compute, so block centres are the default.

The client's GUI height is ``ceil(h / s)``: the last GUI row may be only partly on screen (1744 px
at scale 3 shows one pixel row of GUI row 581, where the hotbar frame ends). :func:`gui_grid` keeps
that partial row (sampled at its first visible pixel row); replicating the row above instead makes
the hotbar unverifiable (0 of 10 frames).

:class:`MotorFastPath` owns its own readers (contexts pinned to GUI scale 1, origin 0, a private
geometry state), so it never shares mutable state with the full-frame sources, which a worker
thread may be running at the same time.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from rsg.core.observation import Frame, ObsChannel, Reading
from rsg.core.stamp import Stamp

FAST_CHANNELS: tuple[ObsChannel, ...] = (ObsChannel.F3, ObsChannel.HUD, ObsChannel.DEATH)
"""What the fast path reads every motor cycle."""


def block_centre(scale: int) -> int:
    """The pixel offset of a GUI block's sample point (the practice mod's ``nearest`` resample)."""
    return max(0, int(scale) // 2)


def gui_grid(px: np.ndarray, scale: int, *, origin: tuple[int, int] = (0, 0), size: tuple[int, int] | None = None, resample: str = "nearest") -> np.ndarray:
    """The game image of ``px`` (``origin``, ``size`` = (w, h); default: the rest of the frame)
    sampled at every GUI block's centre: ``ceil(h / scale)`` x ``ceil(w / scale)`` x C, contiguous.

    A partial last block row / column (the client's GUI is ``ceil`` sized) is sampled at its
    nearest visible pixel, never replicated from the block before it."""
    s = int(scale)
    x0, y0 = int(origin[0]), int(origin[1])
    if size is None:
        w, h = px.shape[1] - x0, px.shape[0] - y0
    else:
        w, h = int(size[0]), int(size[1])
    game = px[y0 : y0 + h, x0 : x0 + w]
    if s <= 1:
        return np.ascontiguousarray(game)
    sh, sw = -(-h // s), -(-w // s)
    if resample == "box":
        return _box_grid(game, s, sh, sw)
    c = block_centre(s)
    out = game[c::s, c::s]
    if out.shape[0] < sh:  # the last block row is shorter than its centre offset
        out = np.concatenate([out, game[h - 1 : h, c::s]], axis=0)
    if out.shape[1] < sw:
        col = game[c::s, w - 1 : w]
        if col.shape[0] < sh:
            col = np.concatenate([col, game[h - 1 : h, w - 1 : w]], axis=0)
        out = np.concatenate([out, col], axis=1)
    return np.ascontiguousarray(out)


def _box_grid(game: np.ndarray, s: int, sh: int, sw: int) -> np.ndarray:
    """Block means (the practice mod's ``box`` resample); a partial last block averages what is visible."""
    import cv2

    h, w = game.shape[:2]
    fh, fw = (h // s) * s, (w // s) * s
    out = np.empty((sh, sw) + game.shape[2:], dtype=game.dtype)
    if fh and fw:
        out[: h // s, : w // s] = cv2.resize(game[:fh, :fw], (w // s, h // s), interpolation=cv2.INTER_AREA).reshape(out[: h // s, : w // s].shape)
    if fh < h:  # partial last row of blocks
        part = game[fh:h].astype(np.float32).mean(axis=0)  # (w, C)
        cols = [part[x0 : x0 + s].mean(axis=0) for x0 in range(0, w, s)]
        out[sh - 1] = np.rint(np.stack(cols)).astype(game.dtype).reshape(out[sh - 1].shape)
    if fw < w:  # partial last column of blocks
        part = game[:fh, fw:w].astype(np.float32).mean(axis=1)  # (fh, C)
        out[: h // s, sw - 1] = np.rint(part.reshape(h // s, s, *part.shape[1:]).mean(axis=1)).astype(game.dtype).reshape(out[: h // s, sw - 1].shape)
    return out


@dataclass
class FastRead:
    """One fast-path read: the readings and what they cost."""

    readings: dict[ObsChannel, Reading[Any]]
    ms: float
    per_source_ms: dict[str, float] = field(default_factory=dict)
    gui_size: tuple[int, int] = (0, 0)


class MotorFastPath:
    """F3 + HUD + death readers over GUI-resolution images (see the module docstring)."""

    def __init__(self, sources: Sequence[Any]) -> None:
        self.sources = list(sources)
        self.reads = 0
        self.last: FastRead | None = None

    @property
    def channels(self) -> tuple[ObsChannel, ...]:
        return tuple(s.channel for s in self.sources)

    @classmethod
    def from_settings(cls, settings: Any, *, facts: Any = None, machine_id: str | None = None, calibration: Any = None) -> "MotorFastPath":
        """Readers for the client profile in ``settings`` with the geometry pinned to GUI scale 1 at
        the origin (the input is already the game image at GUI resolution). Raises NotConfigured
        without the client jar, like the full sources."""
        from rsg.perception.calibration.store import CalibrationStore
        from rsg.perception.hud.factory import hud_gui_context_from_settings
        from rsg.perception.hud.source import HudSource
        from rsg.perception.overlay.death import DeathSource
        from rsg.perception.overlay.f3 import F3Source
        from rsg.perception.overlay.factory import overlay_context_from_settings
        from rsg.perception.overlay.geometry import GeometryState

        record = calibration or CalibrationStore.from_settings(settings, machine_id).load(settings.client)
        rec1 = pinned_gui_record(record)
        geo = GeometryState()
        octx, _ = overlay_context_from_settings(settings, facts=facts, machine_id=machine_id, calibration=rec1, geometry=geo)
        hctx = hud_gui_context_from_settings(settings, facts=facts, machine_id=machine_id, calibration=rec1, geometry=geo)
        return cls([F3Source(octx), HudSource(hctx), DeathSource(octx)])

    def read(self, gui_px: np.ndarray, stamp: Stamp, *, frame_id: int, wall: float | None = None) -> FastRead:
        """Read every fast source on ``gui_px`` (the game image at GUI resolution). Never raises: a
        failing reader gives an UNKNOWN reading, like the body's full read."""
        frame = Frame(frame_id=frame_id, pixels=gui_px, wall=time.monotonic() if wall is None else wall, gui_scale=1, source="perception.fast")
        out: dict[ObsChannel, Reading[Any]] = {}
        per: dict[str, float] = {}
        t0 = time.perf_counter()
        for src in self.sources:
            t1 = time.perf_counter()
            try:
                out[src.channel] = src.read_frame(frame, stamp)
            except Exception as exc:  # noqa: BLE001 - perception degrades to UNKNOWN
                out[src.channel] = Reading.unknown(provenance=src.provenance, stamp=stamp, source=src.source_id, detail=f"fast path: {exc!r}")
            per[src.source_id] = (time.perf_counter() - t1) * 1000.0
        fr = FastRead(out, (time.perf_counter() - t0) * 1000.0, per, (gui_px.shape[1], gui_px.shape[0]))
        self.reads += 1
        self.last = fr
        return fr


def pinned_gui_record(record: Any) -> Any:
    """``record`` with its glyph geometry pinned to GUI scale 1 at the image origin."""
    glyph = record.glyph.model_copy(update={"gui_scale": 1, "origin_x_px": 0, "origin_y_px": 0, "content_size_px": None})
    return record.model_copy(update={"glyph": glyph})


__all__ = ["FAST_CHANNELS", "FastRead", "MotorFastPath", "block_centre", "gui_grid", "pinned_gui_record"]
