"""Instant multi-view sweeps: freeze, turn and grab every view, unfreeze, analyse afterwards.

Every multi-view capture (the vision spotter's ring, ``commander.survey``, the spawn survey, the
detection sweep) used to do a closed-loop ``look_to`` plus a full capture per view: about one
second of wall time per view, with the world running, the camera visibly stepping round (live S1
2026-10-07, attempt 162022: 4 views in ~4 s, 8 views in ~8 s; ``commander.survey`` timed out its
8 s budget twice). The user: "it should be able to do that without me even seeing, in a split
second; it's a machine".

:func:`quick_sweep` does the "turn, grab, analyse later" pattern through a quick-view port (the
run's ``ctx.extras["quick_views"]``, :class:`rsg.bodies.pixel.sweep.ModQuickViews`):

1. In TRAINING (think pauses freeze ticks: the pause actuator's ``variant_label`` is
   ``tick_freeze``) the world is frozen for the turns, so the sweep costs ~0 IGT. With any other
   pause actuator (the Esc menu would swallow the look events) the turns run with the world going:
   still only a fraction of a second.
2. Each view is one exact turn and the first frame rendered after it (1-2 frames, ~35-70 ms).
   No settle sleep, no perception between turns.
3. After the unfreeze, the requested channels are read on every stored frame (``channels``; F3 for
   the facing the view really had) and folded into the motor's hazard memory like any capture.

None when no port is installed (a SimBody, OS input or window-image capture): the caller keeps its
closed-loop path.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from rsg.core.clock import PauseReason
from rsg.core.observation import ObsChannel
from rsg.core.units import Facing, wrap_degrees

from .context import F3, MotorContext, fail
from .sense import Snapshot

log = logging.getLogger(__name__)

MISMATCH_DEG = 5.0
MISMATCH_DISABLE_FRAC = 0.5
"""Frozen sweeps are given up only when at least this share of a sweep's views (and two) show another
facing: a client that ignores look events while frozen mismatches every view after the first, while one
F3 misread or one slow frame must not turn the freeze off for the rest of the run."""
"""A view whose F3 facing (read from its own frame) is further than this from the commanded facing
did not get its turn before the grab. Should a frozen sweep show that (the client not applying look
events while its ticks are frozen: never seen offline, to confirm live), the port's ``freeze_ok`` is
cleared and later sweeps run with the world going."""

QUICK_VIEWS_EXTRA = "quick_views"
"""Context-extras key of the run's quick-view port (installed by the runner for a PixelBody with
practice-mod input and frames; absent otherwise)."""

FREEZE_VARIANT = "tick_freeze"


@dataclass
class SweepView:
    """One view of a sweep: its raw frame, the facing it was turned to, and (after the analysis)
    the snapshot read from that frame."""

    frame: Any
    commanded: Facing
    snap: Snapshot | None = None

    @property
    def facing(self) -> Facing:
        """The F3 facing read from this view's frame, else the commanded (exact) facing."""
        f = self.snap.facing if self.snap is not None else None
        return f if f is not None else self.commanded


@dataclass
class Sweep:
    views: list[SweepView] = field(default_factory=list)
    turn_s: float = 0.0  # wall time from the first turn to the last frame grabbed (what the player sees)
    analyse_s: float = 0.0  # perception on the stored frames, after the unfreeze
    frozen: bool = False
    mismatched: int = 0  # views whose F3 facing is not the commanded one (the turn did not land before the grab)

    @property
    def snaps(self) -> list[Snapshot]:
        return [v.snap for v in self.views if v.snap is not None]


def quick_port(mc: MotorContext) -> Any | None:
    """The run's quick-view port, when one is installed and usable."""
    port = mc.ctx.extras.get(QUICK_VIEWS_EXTRA)
    if port is None or not callable(getattr(port, "view", None)) or not callable(getattr(port, "read", None)):
        return None
    return port


def freezes_ticks(mc: MotorContext) -> bool:
    """Think pauses freeze ticks (TRAINING): the sweep turns with the world frozen. A world this motor
    context's own move-pause-check left frozen stays frozen for the sweep (the aim and walk primitives
    end that way in TRAINING; resuming it only to turn would spend game time and show the turns: the
    adversarial review 2026-10-07 found every sweep right after a stepped look ran unfrozen). A pause
    taken by anyone else is never used (``require_not_foreign_pause`` stops the sweep first)."""
    if not mc.pause_tier:
        return False
    if mc.ctx.clock.paused and not mc.own_pause:
        return False
    if getattr(quick_port(mc), "freeze_ok", True) is False:
        return False
    actuator = getattr(mc.ctx.pause, "actuator", None)
    return getattr(actuator, "variant_label", None) == FREEZE_VARIANT


def ring(base_yaw: float, pitch: float, views: int) -> list[Facing]:
    """``views`` headings 360/views apart from ``base_yaw`` (clockwise), all at ``pitch``."""
    n = max(1, int(views))
    return [Facing(wrap_degrees(base_yaw + k * 360.0 / n), float(pitch)) for k in range(n)]


async def quick_sweep(
    mc: MotorContext,
    facings: Sequence[Facing],
    *,
    channels: Iterable[ObsChannel] = (F3,),
    start: Facing | None = None,
    freeze: bool = True,
) -> Sweep | None:
    """Turn through ``facings`` grabbing one frame each, then read ``channels`` on every frame.

    ``start``: the facing now (default: one F3 capture). None when no quick-view port is installed
    or the start facing is unknown (the caller's closed-loop path runs instead)."""
    port = quick_port(mc)
    if port is None or not facings:
        return None
    if start is None:
        s0 = await mc.snap(F3)
        start = s0.facing
        if start is None:
            return None
    mc.check_cancel()
    mc.require_not_foreign_pause()
    frozen = freeze and freezes_ticks(mc)
    out = Sweep(frozen=frozen)

    async def turns() -> None:
        cur = start
        for f in facings:
            mc.check_cancel()
            if getattr(mc.body, "lease_active", True) is False:
                raise fail("core.preempted", "the body lease was taken during the sweep")
            pitch = max(-90.0, min(90.0, float(f.pitch)))
            frame = await port.view(wrap_degrees(f.yaw - cur.yaw), pitch - cur.pitch)
            out.views.append(SweepView(frame, Facing(wrap_degrees(f.yaw), pitch)))
            cur = Facing(f.yaw, pitch)

    t0 = time.perf_counter()
    if frozen:
        async with mc.ctx.pause.think(PauseReason.AIM_CHECK):
            await turns()
    else:
        await mc.ensure_running()
        await turns()
    t1 = time.perf_counter()
    out.turn_s = t1 - t0
    chans = frozenset(channels)
    if chans:
        from .hazards import memory

        for v in out.views:
            v.snap = Snapshot(await port.read(v.frame, chans), mc.risk.min_perception_confidence)
            memory(mc).observe(mc, v.snap)
        if out.views and out.views[-1].snap is not None:
            mc.last = out.views[-1].snap
        for v in out.views:
            f = v.snap.facing if v.snap is not None else None
            if f is not None and (abs(wrap_degrees(f.yaw - v.commanded.yaw)) > MISMATCH_DEG or abs(f.pitch - v.commanded.pitch) > MISMATCH_DEG):
                out.mismatched += 1
        if frozen and out.mismatched >= max(2, MISMATCH_DISABLE_FRAC * len(out.views)):
            log.warning("instant sweep: %d of %d frozen views show another facing than commanded; later sweeps run unfrozen", out.mismatched, len(out.views))
            try:
                port.freeze_ok = False
            except AttributeError:  # pragma: no cover - a port without attributes
                pass
    out.analyse_s = time.perf_counter() - t1
    return out


async def instant_sweep(mc: MotorContext, yaws: Sequence[float], pitch: float, *, restore: bool = True) -> list[tuple[float, float, Any, Any]]:
    """``[(yaw, pitch, frame, f3)]`` for each of ``yaws`` at ``pitch``, the facing restored afterwards
    (the contract of Direct v2's ``scan``, docs/DIRECT_V2.md section 3). Through :func:`quick_sweep`
    when the run has a quick-view port (the restoring turn is one more view, inside the freeze); else
    a closed-loop look and a capture per view (``frame`` is then the body's ``last_frame``, None on a
    body without frames). Yaw / pitch are the F3 facing read from the view's own frame when known."""
    from .primitives.aim import look_to

    s0 = await mc.snap(F3)
    start = s0.facing
    facings = [Facing(wrap_degrees(float(y)), float(pitch)) for y in yaws]
    plan = facings + ([start] if restore and start is not None else [])
    sw = await quick_sweep(mc, plan, channels=(F3,), start=start) if start is not None else None
    if sw is not None:
        out: list[tuple[float, float, Any, Any]] = []
        for v in sw.views[: len(facings)]:
            f = v.facing
            out.append((f.yaw, f.pitch, v.frame, v.snap.f3 if v.snap is not None else None))
        return out
    out = []
    for f in facings:
        await look_to(mc, f, tol_deg=3.0)
        s = await mc.snap(F3)
        g = s.facing or f
        out.append((g.yaw, g.pitch, getattr(mc.body, "last_frame", None), s.f3))
    if restore and start is not None:
        await look_to(mc, start, tol_deg=1.0)
    return out


__all__ = ["FREEZE_VARIANT", "instant_sweep", "QUICK_VIEWS_EXTRA", "Sweep", "SweepView", "freezes_ticks", "quick_port", "quick_sweep", "ring"]
