"""The capture geometry decision: one per frame, shared by the overlay and the HUD / GUI readers.

Where the game image sits inside a captured frame and at which GUI scale it is drawn is
measured, not assumed (the profile's scale and the running client disagree: "Auto" on a
Retina window is 7, a player switches 7 -> 5 in the options). A measurement is cached per
captured-frame size, and **re-validated on every frame** by cheap, bit-exact checks at the
cached geometry:

* ``f3``: the F3 first line (``Minecraft <version>``) decodes exactly at the cached origin
  and scale (also through a menu's dim);
* ``hotbar``: the hotbar sprite verifies at the cached scale (also through the dim),
  registered by the HUD context;
* ``gui``: a menu's language-keyed title at its title row, or at least two 20-unit buttons
  whose labels decode exactly to language values (title screen, world list, death screen,
  Game Menu, F3+Esc label), registered by the HUD / GUI context. Runs only when F3 and the
  hotbar do not verify.

When none verifies, the other candidate scales are scanned at the cached origin (a GUI
scale change), throttled after the first unverified frame; a full probe (F3 search with
title-bar detection) runs on the same throttle. A frame that shows neither F3 nor the
hotbar nor a menu (F1, loading) keeps the cached decision.

:class:`GeometryState` holds the decision. The overlay sources' context and the HUD / GUI
context of one body share one state (:func:`shared_geometry_state`; the factories do this),
so the F3, chat, HUD and screen readers of a frame always use the same geometry: the first
reader to ask decides for the frame, the others reuse that decision.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any, Callable

import numpy as np


@dataclass(frozen=True, slots=True)
class FrameGeometry:
    """The game image inside a captured frame: pixel origin and size, and the GUI scale.

    ``source``: ``"calibration"`` (pinned by a calibration record), ``"probe"`` (measured on
    the F3 first line), ``"hotbar"`` (scale verified from the HUD hotbar; origin from the
    title-bar detection or an earlier F3 measurement), ``"gui"`` (scale verified from a menu's
    title or labelled buttons), ``"screen"`` (adopted by the screen reader's scale probe) or
    ``"fallback"`` (declared / "Auto" scale, nothing verified yet).
    """

    x: int
    y: int
    w: int
    h: int
    scale: int
    source: str


class FrameView:
    """A captured frame as the geometry validators see it: its pixels and per-frame memos."""

    __slots__ = ("pixels", "memo")

    def __init__(self, pixels: np.ndarray) -> None:
        self.pixels = pixels
        self.memo: dict[Any, Any] = {}

    def game(self, geo: FrameGeometry) -> np.ndarray:
        return self.pixels[geo.y : geo.y + geo.h, geo.x : geo.x + geo.w]


Validator = Callable[[FrameView, FrameGeometry], bool]
"""True when this frame proves ``geometry`` (the cue decodes / verifies there exactly)."""


def frame_key(px: np.ndarray) -> tuple[Any, ...]:
    """Identity of a frame's pixels: buffer identity plus a pixel sample (a new frame can reuse a
    freed frame's buffer, and tests redraw arrays in place)."""
    return (id(px), px.shape, px.__array_interface__["data"][0], hash(px[::37, ::41].tobytes()))


Size = tuple[int, int]


class GeometryState:
    """Measured geometries per captured-frame size, the validators, and the per-frame decision."""

    SCAN_INTERVAL = 10
    """Unverified frames between scans of the other GUI scales (the first unverified frame scans)."""

    PROBE_RETRY_FRAMES = 40
    """Unverified frames between full F3 probes (about 2 s at 20 Hz; the first unverified frame probes)."""

    def __init__(self) -> None:
        self.measured: dict[Size, FrameGeometry] = {}
        self.by_game: dict[Size, int] = {}  # game-image size -> scale verified before any measurement of the frame size
        self.declared_at: dict[Size, int | None] = {}  # the declared (frame / profile) scale when the measurement was made
        self.validators: dict[str, Validator] = {}
        self._unverified: dict[Size, int] = {}
        self._frame: tuple[tuple[Any, ...], FrameGeometry, dict[str, Any]] | None = None

    # -- validators ---------------------------------------------------------------------------------------
    def register(self, name: str, fn: Validator) -> None:
        """Add (or replace) a validator; they run in registration order, cheapest first."""
        self.validators[name] = fn

    def verify(self, view: FrameView, geo: FrameGeometry) -> str | None:
        """Name of the first validator this frame satisfies at ``geo``, or None."""
        for name, fn in self.validators.items():
            if fn(view, geo):
                return name
        return None

    def scan(self, view: FrameView, base: FrameGeometry, scales: list[int], source_of: Callable[[str], str]) -> FrameGeometry | None:
        """The one other scale (same origin) at which a validator verifies; None when none or several do."""
        hits: list[FrameGeometry] = []
        for s in scales:
            if s == base.scale:
                continue
            g = replace(base, scale=s)
            who = self.verify(view, g)
            if who is not None:
                hits.append(replace(g, source=source_of(who)))
        return hits[0] if len(hits) == 1 else None

    # -- throttles ----------------------------------------------------------------------------------------
    def due(self, size: Size, interval: int) -> bool:
        return self._unverified.get(size, 0) % max(1, interval) == 0

    def unverified(self, size: Size) -> None:
        self._unverified[size] = self._unverified.get(size, 0) + 1

    def verified(self, size: Size) -> None:
        self._unverified.pop(size, None)

    # -- decisions ----------------------------------------------------------------------------------------
    def adopt(self, size: Size, geo: FrameGeometry, declared: int | None = None) -> None:
        self.measured[size] = geo
        if declared is not None or size not in self.declared_at:
            self.declared_at[size] = declared
        self.by_game.pop((geo.w, geo.h), None)
        self.verified(size)

    def adopt_game_scale(self, w: int, h: int, scale: int, source: str) -> None:
        """A scale verified by a reader that only knows the game-image size (``w`` x ``h``)."""
        hit = False
        for size, geo in list(self.measured.items()):
            if (geo.w, geo.h) == (w, h):
                self.measured[size] = replace(geo, scale=int(scale), source=source)
                self.verified(size)
                hit = True
        if not hit:
            self.by_game[(w, h)] = int(scale)
        if self._frame is not None:
            key, geo, info = self._frame
            if (geo.w, geo.h) == (w, h) and geo.source != "calibration":
                self._frame = (key, replace(geo, scale=int(scale), source=source), info)

    def decided(self, key: tuple[Any, ...]) -> FrameGeometry | None:
        if self._frame is not None and self._frame[0] == key:
            return self._frame[1]
        return None

    def frame_info(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
        """What the decision for this frame was based on (``verified_by``, ``probed``)."""
        if self._frame is not None and self._frame[0] == key:
            return self._frame[2]
        return None

    def remember(self, key: tuple[Any, ...], geo: FrameGeometry, **info: Any) -> None:
        self._frame = (key, geo, dict(info))

    def forget(self) -> None:
        self.measured.clear()
        self.by_game.clear()
        self.declared_at.clear()
        self._unverified.clear()
        self._frame = None


_SHARED: "OrderedDict[tuple[Any, ...], tuple[object, GeometryState]]" = OrderedDict()
_SHARED_MAX = 8


def shared_geometry_state(owner: object, *key: Any) -> GeometryState:
    """The geometry state shared by every context built for ``owner`` (the body's Settings object).

    The overlay factory and the HUD / GUI factory are called separately with the same Settings;
    this hands both the same state, so their readers can never disagree about the GUI scale.
    The owner is held (its ``id`` stays unique); the registry keeps the last few owners.
    """
    k = (id(owner), *key)
    hit = _SHARED.get(k)
    if hit is not None and hit[0] is owner:
        _SHARED.move_to_end(k)
        return hit[1]
    st = GeometryState()
    _SHARED[k] = (owner, st)
    while len(_SHARED) > _SHARED_MAX:
        _SHARED.popitem(last=False)
    return st
