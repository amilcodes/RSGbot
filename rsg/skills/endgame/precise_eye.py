"""Precise eye measurement: exact yaw from counts + sub-pixel sprite, behind ``EndgameConfig.precise_eye`` (OFF).

Used by :func:`rsg.skills.endgame.eyes.measure_throw` when the flag is on (two hooks: prepare
before the throw, measure right after it). Everything else in the throw (watching the eye,
the F3-aligned measurement kept as a cross-check, pickup, recording) is unchanged.

Sequence
    1. ``prepare`` (after the throw facing is set, camera still): start an
       :class:`~rsg.calculators.yaw_ledger.AxisLedger` for the run's sensitivity (None unless it
       is a lattice sensitivity), read the F3 yaw, then turn by the planned probe counts (at most
       16 counts = 0.25 degree each) and re-read until one grid index is left (about 4 reads).
       With the F3+C reader enabled one clipboard read replaces the probes. Every turn goes
       through ``body.look(..., REL)`` and the ledger takes the counts the BODY REPORTS sent.
    2. ``measure`` (after the throw): read the eye tracker's sprite position; if the eye is more
       than ``precise_centre_tol_deg`` off the crosshair, turn by exact counts to centre it (this
       removes the FOV-calibration term); then grab ``precise_frames`` full-resolution frames,
       mask the sprite with the perception colour book, register it
       (:func:`~rsg.calculators.eye_subpixel.register_sprite`) and convert to a bearing with the
       exact yaw (:func:`~rsg.calculators.precise_eye.error_budget`). The median bearing is the
       measurement; its sigma is the median budget plus the F3 pitch rounding's effect.

Any missing piece (non-lattice sensitivity, a body that does not report counts or has no
frame source, an inconsistent ledger, an unregistrable sprite) returns None with a note, and
the caller keeps the existing F3-aligned measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from rsg.calculators.eye_subpixel import SpriteTemplate, disc_template, jar_template, register_sprite
from rsg.calculators.precise_eye import CameraCalibration, PreciseBearing, error_budget
from rsg.calculators.yaw_ledger import AxisLedger, ProbePlan
from rsg.core.body import LookMode
from rsg.core.observation import ObsChannel
from rsg.motor.context import F3
from rsg.motor.fov import client_profile, fov_in_force
from rsg.perception.detector.camera import CameraModel

PROBE_SETTLE_TICKS = 2
CROP_HALF_PX = 260  # crop half-size around the tracker's sprite centre (a sprite at 4 blocks is ~250 px wide)


@dataclass
class PreciseSession:
    ledger: AxisLedger
    reads: int = 0
    notes: list[str] = field(default_factory=list)


def _colour_book(body: Any) -> Any:
    """The perception colour book of a pixel body (its eye-track source's), else the defaults."""
    for src in getattr(body, "sources", None) or []:
        sprites = getattr(src, "sprites", None)
        book = getattr(sprites, "book", None)
        if book is not None:
            return book
    shared = getattr(body, "shared", None) or getattr(getattr(body, "perception", None), "shared", None)
    if shared is not None and getattr(shared, "book", None) is not None:
        return shared.book
    from rsg.perception.vision.colour import ColourBook

    return ColourBook.defaults()


def _template(run: Any) -> SpriteTemplate:
    """The ender eye's footprint from the user's jar (``extras["assets"]``, else the configured
    jar path), else the synthetic disc with the same footprint."""
    import os

    ctx = getattr(run, "ctx", None)
    assets = (getattr(ctx, "extras", None) or {}).get("assets")
    try:
        if assets is None and os.environ.get("RSG__PATHS__CLIENT_JAR_PATH"):
            from rsg.core.assets import JarAssetSource

            assets = JarAssetSource(os.environ["RSG__PATHS__CLIENT_JAR_PATH"])
        t = jar_template(assets) if assets is not None else None
    except Exception:  # noqa: BLE001 - an unreadable jar falls back to the footprint shape
        t = None
    return t or disc_template()


class PreciseEye:
    """One measurement's ledger and the two hooks."""

    def __init__(self, run: Any, session: PreciseSession, f3c: Any = None) -> None:
        self.run = run
        self.s = session
        self.f3c = f3c

    # -- turning by exact counts ----------------------------------------------------------------------
    async def _turn(self, counts: int) -> int:
        led = self.s.ledger
        await self.run.mc.ensure_running()
        r = await self.run.ctx.body.look(counts * led.q / led.units_per_count, 0.0, LookMode.REL)
        sent = (getattr(r, "detail", None) or {}).get("counts")
        if not getattr(r, "ok", False) or not isinstance(sent, (list, tuple)) or not sent:
            raise _Unavailable(f"the body did not report the counts it sent ({getattr(r, 'reason', None)})")
        led.turn(int(sent[0]))
        await self.run.mc.wait(PROBE_SETTLE_TICKS)
        return int(sent[0])

    async def _read_f3_yaw(self) -> float | None:
        """Two agreeing F3 reads (a stale frame right after a turn must not filter the set)."""
        last: float | None = None
        for _ in range(4):
            s = await self.run.snap(F3)
            y = s.facing.yaw if s.facing is not None else None
            if y is not None and last is not None and abs(y - last) < 1e-6:
                return y
            last = y
            await self.run.mc.wait(1)
        return None

    # -- hooks ----------------------------------------------------------------------------------------
    @classmethod
    async def prepare(cls, run: Any, *, f3c: Any = None, max_reads: int = 8) -> "PreciseEye | None":
        """Anchor the yaw ledger (module docstring step 1); None when the precise path is unavailable."""
        sens = client_profile(run.mc).mouse_sensitivity
        led = AxisLedger.for_sensitivity(sens)
        if led is None:
            run.note(f"precise eye: sensitivity {sens} is not a lattice sensitivity (needs 0.058765005); F3-aligned path")
            return None
        pe = cls(run, PreciseSession(led), f3c)
        try:
            await pe._anchor(max_reads)
        except _Unavailable as e:
            run.note(f"precise eye unavailable: {e}")
            return None
        return pe

    async def _anchor(self, max_reads: int) -> None:
        led = self.s.ledger
        if self.f3c is not None and getattr(self.f3c, "available", False):
            reading = await self.f3c.read()
            if reading is not None:
                led.observe_f3c(reading.yaw_text)
                self.s.reads += 1
                if led.exact:
                    return
        for attempt in range(2):
            y = await self._read_f3_yaw()
            if y is None:
                raise _Unavailable("F3 yaw unreadable")
            led.observe_f3(f"{y:.1f}")
            self.s.reads += 1
            while not led.exact and not led.inconsistent and self.s.reads < max_reads:
                plan: ProbePlan = led.plan_probe()
                if plan.counts == 0:
                    break
                await self._turn(plan.counts)
                y = await self._read_f3_yaw()
                if y is None:
                    raise _Unavailable("F3 yaw unreadable while probing")
                led.observe_f3(f"{y:.1f}")
                self.s.reads += 1
            if led.exact:
                return
            if led.inconsistent and attempt == 0:  # a misread: start over once from every index
                self.s.notes.append("ledger inconsistent; re-anchoring from scratch")
                self.s.ledger = led = AxisLedger(led.q, units_per_count=led.units_per_count)
                self.s.reads = 0
                continue
            break
        raise _Unavailable(f"yaw ledger not exact after {self.s.reads} reads ({led.size} candidates)")

    async def measure(self, throw_id: int | None, *, frames: int = 3, centre_tol_deg: float = 1.0, calib: CameraCalibration = CameraCalibration()) -> PreciseBearing | None:
        """Module docstring step 2; None (with a note) when it cannot measure."""
        run = self.run
        try:
            return await self._measure(throw_id, frames, centre_tol_deg, calib)
        except _Unavailable as e:
            run.note(f"precise eye: {e}; F3-aligned path")
            return None

    async def _measure(self, throw_id: int | None, frames: int, centre_tol_deg: float, calib: CameraCalibration) -> PreciseBearing | None:
        run = self.run
        led = self.s.ledger
        src = getattr(run.ctx.body, "capture_source", None)
        if src is None or not hasattr(src, "grab"):
            raise _Unavailable("the body has no frame source")
        book = _colour_book(run.ctx.body)
        model = book.get("eye_sprite") if hasattr(book, "get") else None
        if model is None:
            raise _Unavailable("no eye_sprite colour model")
        tpl = _template(run)
        out: list[PreciseBearing] = []
        centred = False
        for _ in range(frames + 4):
            if len(out) >= frames:
                break
            s = await run.snap(F3, ObsChannel.EYE_TRACK)
            e = s.eye
            if e is None or (throw_id is not None and e.throw_id != throw_id) or not e.samples:
                await run.mc.wait(2)
                continue
            smp = e.samples[-1]
            if smp.center_px is None or smp.yaw_offset_deg is None:
                await run.mc.wait(2)
                continue
            if not centred and abs(smp.yaw_offset_deg) > centre_tol_deg:
                await self._turn(int(round(smp.yaw_offset_deg / led.q)))
                centred = True
                continue
            yaw = led.value_deg()
            if yaw is None:
                raise _Unavailable("ledger lost exactness")
            pitch = s.facing.pitch if s.facing is not None else None
            if pitch is None:
                raise _Unavailable("F3 pitch unreadable")
            frame = await src.grab()
            px = frame.pixels
            h, w = px.shape[:2]
            cam = CameraModel(w, h, fov_in_force(run.mc, s))
            # the tracker's centre is in the perception frame's pixels; scale to this frame
            sw, sh = (getattr(run.mc.config, "screen_px", None) or (w, h))
            cu, cv = smp.center_px[0] * w / float(sw), smp.center_px[1] * h / float(sh)
            x0, y0 = max(0, int(cu) - CROP_HALF_PX), max(0, int(cv) - CROP_HALF_PX)
            crop = px[y0 : min(h, int(cv) + CROP_HALF_PX), x0 : min(w, int(cu) + CROP_HALF_PX)]
            mask = np.asarray(model.mask(crop), dtype=float)
            if mask.max() > 1.0:
                mask = mask / 255.0
            fix = register_sprite(mask, tpl, origin=(float(x0), float(y0)), frame_size=(w, h))
            if not fix.ok:
                run.note(f"precise eye: registration refused ({'; '.join(fix.warnings)})")
                await run.mc.wait(2)
                continue
            pb = error_budget(fix, cam, yaw, pitch, eye_distance_blocks=None, calib=calib)
            # the F3 pitch is a tenth-rounded value: add its effect on the bearing
            hi = error_budget(fix, cam, yaw, pitch + 0.05, eye_distance_blocks=None, calib=calib).bearing_deg
            dp = abs(((hi - pb.bearing_deg) + 180.0) % 360.0 - 180.0) / math.sqrt(3.0)
            comps = {**pb.components, "pitch_rounding": dp}
            out.append(PreciseBearing(pb.bearing_deg, math.hypot(pb.sigma_deg, dp), comps, pb.offset_deg, fix))
            await run.mc.wait(1)
        if not out:
            raise _Unavailable("no registrable eye sprite in the frames")
        bs = np.array([p.bearing_deg for p in out])
        ref = bs[0]
        rel = ((bs - ref + 180.0) % 360.0) - 180.0
        k = int(np.argsort(rel)[len(rel) // 2])
        best = out[k]
        spread = float(np.max(rel) - np.min(rel)) if len(rel) > 1 else 0.0
        sigma = float(np.median([p.sigma_deg for p in out]))
        if spread > 4.0 * sigma:
            run.note(f"precise eye: frame bearings spread {spread:.4f} deg (> 4 sigma); sigma widened")
            sigma = max(sigma, spread / 2.0)
        comps = {**best.components, "frames": float(len(out)), "frame_spread": spread, "ledger_reads": float(self.s.reads)}
        return PreciseBearing(best.bearing_deg, sigma, comps, best.offset_deg, best.fix)


class _Unavailable(Exception):
    pass


__all__ = ["PreciseEye", "PreciseSession"]
