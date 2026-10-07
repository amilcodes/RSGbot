"""The instant survey port: turn, grab, analyse later (practice mod input + mod frames only).

Live S1 2026-10-07 (attempt 162022): a 4-view look-around took about 4 s of wall time and an
8-view one about 8 s, visibly turning a quarter at a time: every view was a closed-loop
``look_to`` (turn, sleep the settle time, full perception for the F3 facing, correct, read again)
followed by another full capture. The user, watching: "it should be able to do that without me
even seeing, in a split second". ``commander.survey`` also timed out its 8 s budget twice.

:class:`ModQuickViews` does one view in one turn and one frame grab, nothing else:

1. **Turn.** The look counts go straight to the mod (``input.events``), computed with the mod's own
   arithmetic (``deg_per_count`` from ``input.engage``: ``0.15 * (0.6 s + 0.2)^3 * 8``), so a turn
   lands exactly; without it the body's calibrated aim gain is used.
2. **Acknowledge.** :meth:`~rsg.shell.mod_input.ModInputBackend.flush` waits for the mod's
   acknowledgement (the event is queued for the render thread) and returns the wall clock then.
3. **Grab.** The render thread applies queued look events at the head of the next frame, so any
   frame whose rendering started after the acknowledgement shows the new facing: its capture time
   (the frame header's ``wall_ms``) is at least one frame period later. :meth:`ScreenCapture.grab_after`
   takes the first captured frame past that point (one or two captures at the mod's 30 Hz
   capture rate: ~35-70 ms) and nothing earlier.

No perception runs between turns: :meth:`read` runs the body's sources on a stored frame
afterwards (:func:`rsg.motor.sweep.quick_sweep` does that once the world runs again).

Expected live timing (2992x1800 frames, 60 fps client, 30 Hz capture): per view ~1 ms to post the
turn, ~1-3 ms to the acknowledgement, 35-70 ms to the first frame captured after it plus the
readback (~5-15 ms for a full frame over the loopback socket); 4 views in about 0.2-0.3 s, 8 views
in about 0.4-0.6 s, plus ~20 ms for the tick freeze and unfreeze round trips (TRAINING). The
offline model in ``tests/body_pixel/test_quick_views.py`` measures the same pipeline against a fake
client with that frame latency.
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from rsg.core.observation import Frame, ObsChannel, Observation

DEFAULT_FRAME_PERIOD_MS = 1000.0 / 60.0
RENDER_MARGIN = 1.25  # a frame may take a little longer to render than the mean period
MIN_PERIOD_MS = 8.0


class ModQuickViews:
    """One view = one exact turn + the first frame rendered after it (see the module docstring)."""

    def __init__(
        self,
        *,
        actuator: Any,
        backend: Any,
        capture: Any,
        read: Callable[[Frame, frozenset[ObsChannel]], Awaitable[Observation]],
        wall_ms: Callable[[], float] | None = None,
    ) -> None:
        self.actuator = actuator
        self.backend = backend
        self.capture = capture
        self._read = read
        self._wall_ms = wall_ms
        self.views = 0
        self.freeze_ok = True  # rsg.motor.sweep clears it if frozen views ever show the wrong facing
        self.turn_ms: list[float] = []
        self.grab_ms: list[float] = []

    @classmethod
    def for_body(cls, body: Any) -> "ModQuickViews | None":
        """The port over a PixelBody whose input backend is the mod's (``flush``) and whose frames
        come from the mod (``grab_after``); None otherwise (OS input or window images)."""
        backend = getattr(getattr(body, "controller", None), "backend", None)
        capture = getattr(body, "capture_source", None)
        grabber = getattr(capture, "grabber", None)
        if not callable(getattr(backend, "flush", None)) or getattr(grabber, "capture_path", None) != "mod" or not callable(getattr(grabber, "grab_after", None)):
            return None
        return cls(actuator=body.actuator, backend=backend, capture=capture, read=body.read_frame)

    # -- the mod's numbers ---------------------------------------------------------------------------------
    @property
    def deg_per_count(self) -> float | None:
        info = getattr(self.backend, "engage_info", None) or {}
        v = info.get("deg_per_count")
        return float(v) if isinstance(v, (int, float)) and v > 0 else None

    def frame_period_ms(self) -> float:
        """The longest a frame takes to render (from the client's fps; 60 fps when unknown)."""
        st = getattr(self.backend, "status", None) or {}
        info = getattr(self.backend, "engage_info", None) or {}
        fps = st.get("fps") if isinstance(st.get("fps"), (int, float)) else info.get("fps")
        period = 1000.0 / float(fps) if isinstance(fps, (int, float)) and fps > 1.0 else DEFAULT_FRAME_PERIOD_MS
        return max(MIN_PERIOD_MS, period) * RENDER_MARGIN

    # -- one view -----------------------------------------------------------------------------------------
    async def turn(self, dyaw: float, dpitch: float) -> float:
        """Send one relative turn; returns the wall clock (ms) after which a rendered frame shows it."""
        dpc = self.deg_per_count
        if dpc is not None:
            dx, dy = int(round(dyaw / dpc)), int(round(dpitch / dpc))
            if (getattr(self.backend, "engage_info", None) or {}).get("invert_y"):
                dy = -dy
            if dx or dy:
                await self.actuator.turn_counts(dx, dy, name="survey.turn")
        elif abs(dyaw) > 1e-6 or abs(dpitch) > 1e-6:
            await self.actuator.turn_degrees(dyaw, dpitch, name="survey.turn")
        ack = await self.backend.flush()
        return float(ack) * 1000.0

    async def view(self, dyaw: float, dpitch: float) -> Frame:
        """Turn by (``dyaw``, ``dpitch``) degrees and return the first frame rendered after the turn."""
        t0 = time.perf_counter()
        ack_ms = await self.turn(dyaw, dpitch)
        t1 = time.perf_counter()
        frame = await self.capture.grab_after(ack_ms + self.frame_period_ms())
        t2 = time.perf_counter()
        self.views += 1
        self.turn_ms.append((t1 - t0) * 1000.0)
        self.grab_ms.append((t2 - t1) * 1000.0)
        return frame

    async def read(self, frame: Frame, channels: frozenset[ObsChannel]) -> Observation:
        """The body's sources on a stored frame (analysis after the sweep)."""
        return await self._read(frame, frozenset(channels))


__all__ = ["ModQuickViews"]
