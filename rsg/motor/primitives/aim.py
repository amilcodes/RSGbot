"""Aiming primitives: F3-closed-loop look, aim at a detection, align on a thrown eye, sweeps.

All of them are closed loops on what perception reports *after* each mouse move:

* :func:`look_to` reads the F3 facing, commands a relative turn, and adapts its estimate of
  the actuator's gain (mouse pixels per degree are calibrated per machine and drift), until
  the error is within tolerance. In the pause tier each step is move-pause-check.
* :func:`aim_at_detection` centres the crosshair on a detection: by ``aim_at_screen`` pixels
  when the body supports it, otherwise by the detection's angular offsets; it re-finds the
  same detection (track id, position tag, class) after every step. It refuses endermen
  (``gate.enderman.never_look_at_head``) unless the caller is a gate exception.
* :func:`align_on_eye` steps the crosshair onto a hovering eye of ender at the alignment FOV
  until the residual is below a twentieth of a degree, and returns the F3 yaw with an error
  estimate (residual, F3 quantisation and pixel quantisation combined).
* :func:`sweep` turns in fixed yaw steps reading a value per heading (entity counter,
  bastion signal, a pie-chart slice) and returns the sub-step peak bearing.

``look_to`` and ``sweep`` also guard ``gate.enderman.never_look_at_head`` from their own
reads: when a detected enderman (within the ``enderman.provoke_look`` range) sits within
``config.enderman_look_cone_deg`` of the crosshair (widened by the angular size of its head
above the detection centre) the camera is pitched down off it at once and the primitive
fails with ``motor.refused_enderman_look``. The skills also carry the ``look_at_enderman``
tag, so the gate removes them whenever the world model sees an enderman.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from typing import Awaitable, Callable

from rsg.core.body import LookMode
from rsg.core.observation import Detection, EyeOutcome, EyeSample, ObsChannel
from rsg.core.evidence import EvidenceKind
from rsg.core.units import Facing, Vec3, wrap_degrees

from ..context import F3, MotorContext, fail
from ..fov import client_profile, fov_for, fov_in_force
from ..geometry import angular_error, facing_toward, parabolic_peak
from ..result import MotorResult
from ..sense import Snapshot, keep
from ..stepping import Stepper

ENDERMAN_CLS = "entity.minecraft.enderman"

ReadFn = Callable[[Snapshot], float | None]


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _clamp_pitch(p: float) -> float:
    return _clamp(p, -90.0, 90.0)


def vertical_fov(mc: MotorContext, snap: Snapshot | None = None) -> float:
    """The vertical FOV in degrees: perception's reading, else what the run's last ``set_fov``
    left in force, else the config, else the run's client profile (:func:`rsg.motor.fov.fov_in_force`)."""
    return fov_in_force(mc, snap)


def screen_size(mc: MotorContext) -> tuple[int, int]:
    if mc.config.screen_px is not None:
        return mc.config.screen_px
    p = client_profile(mc)
    return (p.window_width, p.window_height)


def degrees_per_pixel(mc: MotorContext, snap: Snapshot | None = None) -> float:
    """Approximate angular size of one pixel at the screen centre (vertical FOV / height)."""
    return vertical_fov(mc, snap) / float(screen_size(mc)[1])


# --- enderman guard ----------------------------------------------------------------------------------------------


def enderman_in_crosshair(mc: MotorContext, snap: Snapshot) -> Detection | None:
    """A detected enderman whose head may be under the crosshair (within the look cone)."""
    cone = mc.config.enderman_look_cone_deg
    try:
        rng = mc.facts.enderman_look_range()
    except Exception:  # noqa: BLE001 - a missing range fact must not disable the guard
        rng = math.inf
    try:
        half_h = 0.5 * mc.facts.num("enderman.height")
    except Exception:  # noqa: BLE001
        half_h = None
    for d in snap.detections_of(ENDERMAN_CLS):
        if d.distance_est is not None and d.distance_est > rng:
            continue
        if d.yaw_offset_deg is None or d.pitch_offset_deg is None:
            return d  # in view with an unknown offset: assume the worst
        if half_h is not None and d.distance_est is not None and d.distance_est > 0:
            head = math.degrees(math.atan2(half_h, d.distance_est))
        else:
            head = 45.0
        # pitch offset positive = below the crosshair; the head sits up to ``head`` degrees above the centre
        if abs(d.yaw_offset_deg) <= cone and -cone <= d.pitch_offset_deg <= cone + head:
            return d
    return None


async def look_off_enderman(mc: MotorContext, snap: Snapshot, d: Detection) -> None:
    """Pitch the camera down past the enderman's body (one raw turn, no further reads)."""
    f = snap.facing
    if f is None:
        return
    off = float(d.pitch_offset_deg or 0.0)
    target = _clamp_pitch(max(f.pitch + off + mc.config.enderman_look_cone_deg + 30.0, 60.0))
    await mc.ensure_running()
    mc.note_turn()
    await mc.body.look(0.0, target - f.pitch, LookMode.REL)


async def _refuse_enderman(mc: MotorContext, snap: Snapshot, d: Detection, where: str, **data: object) -> None:
    if mc.minimal:  # MotorConfig.safety minimal: a warning; the camera stays where the caller put it
        mc.soft_refusal("motor.refused_enderman_look", f"an enderman is under the crosshair {where} (gate.enderman.never_look_at_head)")
        return
    await look_off_enderman(mc, snap, d)
    raise fail("motor.refused_enderman_look", f"an enderman is under the crosshair {where} (gate.enderman.never_look_at_head); looked down", evidence=keep([snap.detection_evidence("enderman near the crosshair")]), data=dict(data))


# --- look_to -----------------------------------------------------------------------------------------------------


async def look_to(mc: MotorContext, target: Facing, tol_deg: float | None = None, *, stepping: bool | None = None, max_steps: int | None = None, enderman_check: bool = True) -> MotorResult:
    """Turn until the F3 facing is within ``tol_deg`` of ``target`` on both axes.

    The effective tolerance is never below half the F3 facing resolution (the overlay prints
    0.1 degree). Pitch targets are clamped to [-90, 90]. With ``enderman_check`` (default) a
    converged facing that puts a detected enderman under the crosshair is pitched down and
    refused (``motor.refused_enderman_look``).

    Under the TRAINING tick freeze every turn is made and read with the world frozen (the
    :class:`~rsg.motor.stepping.Stepper`), and a read the world has not moved since (frozen, no
    turn) is not repeated: an exact practice-mod turn lands within half a count (0.075 deg), so a
    look is one read before and one after the turn, at no game time.
    """
    stepped = mc.stepping if stepping is None else (stepping and mc.pause_tier)
    # move-pause-check under the tick freeze: the first read is frozen too (inside a dig primitive's
    # frozen_reads scope it is anyway, also with stepping off)
    async with mc.frozen_reads() if stepped else contextlib.nullcontext():
        return await _look_to(mc, target, tol_deg, stepping=stepping, max_steps=max_steps, enderman_check=enderman_check)


async def _look_to(mc: MotorContext, target: Facing, tol_deg: float | None, *, stepping: bool | None, max_steps: int | None, enderman_check: bool) -> MotorResult:
    cfg = mc.config
    tol = max(float(tol_deg if tol_deg is not None else cfg.aim_tol_deg), 0.5 * mc.facts.facing_precision)
    goal = Facing(target.yaw, _clamp_pitch(target.pitch))
    steps = max_steps or cfg.aim_max_steps
    lo, hi = cfg.aim_gain_bounds
    s = await mc.read(F3)
    f = s.facing
    if f is None:
        raise fail("motor.f3_unreadable", "facing unknown before turning")
    start = f
    gain = [1.0, 1.0]
    refused: list[str] = []
    stale_reads = 0
    async with Stepper(mc, enabled=stepping, turns=True) as st:
        for i in range(steps + 1):
            ey, ep = angular_error(f, goal)
            if abs(ey) <= tol and abs(ep) <= tol:
                if enderman_check and (em := enderman_in_crosshair(mc, s)) is not None:
                    await _refuse_enderman(mc, s, em, f"at {f.yaw:.1f}/{f.pitch:.1f}")
                ev = s.f3_evidence(f"facing {f.yaw:.1f}/{f.pitch:.1f} within {tol:.2f} deg of {goal.yaw:.1f}/{goal.pitch:.1f}", before=(start.yaw, start.pitch), after=(f.yaw, f.pitch))
                return MotorResult.success([ev], data={"facing": (f.yaw, f.pitch), "error_deg": (ey, ep), "steps": i, "gain": tuple(gain), "pauses": st.pauses, "stale_reads": stale_reads})
            if i == steps:
                break
            cy, cp = ey / gain[0], ep / gain[1]
            prev = f

            # a read that still shows the facing from before a commanded turn is a stale frame (the
            # frame source lags the look event: live background mode 2026-10-07, N2-N5). Acting on it
            # re-commands the same correction, and a proportional loop with a one-step-late read
            # oscillates without converging (pitch +-28 deg for 14 steps). After the turn, probe
            # (before the Esc menu's pause hides nothing; under the tick freeze after the freeze, at
            # no game time) until the turn shows.
            expect = max(abs(cy) * gain[0], 0.0 if abs(prev.pitch) >= 89.9 and cp * prev.pitch > 0 else abs(cp) * gain[1])
            probe_stale = expect >= max(1.0, 4 * mc.facts.facing_precision)
            turned = [False, False]  # the turn was sent; it was sent with the world frozen

            async def turn(cy: float = cy, cp: float = cp) -> None:
                r = await mc.look(cy, cp, LookMode.REL)  # the body's turn; under the tick freeze the frozen exact turn
                if r is not None and getattr(r, "ok", True) is False:
                    # the body refused the turn (e.g. the screen reading was not in-game): counted
                    # and named in the failure detail (live S1 2026-10-07: pitch stuck 15 deg off
                    # for 14 steps with no trace of why)
                    refused.append(str(getattr(r, "reason", None) or "refused"))
                    return
                turned[0], turned[1] = True, bool((getattr(r, "detail", None) or {}).get("frozen"))

            async def stale_check(prev: Facing = prev, probe_stale: bool = probe_stale) -> None:
                nonlocal stale_reads
                if not turned[0]:
                    return
                for _ in range(cfg.aim_stale_rereads if probe_stale else 0):
                    # a raw capture, not mc.snap: the probe only reads the facing and must not replace
                    # mc.last or feed the hazard memory (a dropout there degraded later primitives)
                    probe = Snapshot(await mc.body.capture(), mc.risk.min_perception_confidence)
                    if probe.facing is None or max(map(abs, angular_error(prev, probe.facing))) >= mc.facts.facing_precision:
                        return
                    stale_reads += 1
                    await asyncio.sleep(cfg.aim_stale_wait_s)
                if probe_stale and cfg.aim_stale_rereads and turned[1] and mc.tick_freeze:
                    # every re-read of the frozen world still shows the facing from before the turn
                    mc.note_frozen_turn_missed(f"a {expect:.1f} deg turn made while frozen did not show after {cfg.aim_stale_rereads} re-reads")

            s = await st.step(turn, verify=stale_check)
            f = s.facing
            if f is None:
                raise fail("motor.f3_unreadable", "facing unknown after a turn")
            oy, op = angular_error(prev, f)
            if abs(cy) >= 1.0 and oy * cy > 0:
                gain[0] = _clamp(0.5 * gain[0] + 0.5 * (oy / cy), lo, hi)
            if abs(cp) >= 1.0 and op * cp > 0 and abs(f.pitch) < 89.9:
                gain[1] = _clamp(0.5 * gain[1] + 0.5 * (op / cp), lo, hi)
    ey, ep = angular_error(f, goal)
    why = f"; {len(refused)} turns refused by the body ({', '.join(sorted(set(refused)))})" if refused else ""
    why += f"; {stale_reads} stale reads re-read" if stale_reads else ""
    raise fail("motor.aim_not_converged", f"error {ey:.2f}/{ep:.2f} deg after {steps} steps; gain {gain[0]:.2f}/{gain[1]:.2f}{why}", evidence=keep([s.f3_evidence("facing after aiming")]), data={"facing": (f.yaw, f.pitch), "error_deg": (ey, ep), "gain": tuple(gain), "refused": refused, "stale_reads": stale_reads})


async def look_at_point(mc: MotorContext, point: Vec3, tol_deg: float | None = None, *, stepping: bool | None = None) -> MotorResult:
    """Aim the crosshair at a world point from the current eye position (F3 feet + eye height)."""
    s = await mc.read(F3)
    feet = s.position
    if feet is None:
        raise fail("motor.f3_unreadable", "position unknown")
    eye = mc.eye(feet)
    if math.dist((eye.x, eye.y, eye.z), (point.x, point.y, point.z)) < 1e-6:
        raise fail("motor.target_mismatch", "point coincides with the eye")
    return await look_to(mc, facing_toward(eye, point, s.facing.yaw if s.facing else 0.0), tol_deg, stepping=stepping)


# --- detections ---------------------------------------------------------------------------------------------------


def _pos_tag(d: Detection) -> str | None:
    for t in d.tags:
        if t.startswith("pos:"):
            return t
    return None


def match_detection(snap: Snapshot, ref: Detection) -> Detection | None:
    """Re-find ``ref`` in a new snapshot: same track id, else same class and position tag,
    else the same class nearest to the previous world bearing."""
    dets = snap.detections
    if dets is None:
        return None
    same_cls = [d for d in dets if d.cls == ref.cls]
    if ref.track_id is not None:
        for d in same_cls:
            if d.track_id == ref.track_id:
                return d
        return None
    tag = _pos_tag(ref)
    if tag is not None:
        for d in same_cls:
            if _pos_tag(d) == tag:
                return d
        return None
    if not same_cls:
        return None
    if ref.world_yaw is None:
        return same_cls[0]
    return min(same_cls, key=lambda d: abs(wrap_degrees((d.world_yaw if d.world_yaw is not None else 1e9) - ref.world_yaw)))


async def aim_at_detection(mc: MotorContext, det: Detection, tol_px: float = 4.0, *, allow_enderman: bool = False) -> MotorResult:
    """Centre the crosshair on ``det`` to within ``tol_px`` pixels (angular equivalent without pixels)."""
    if det.cls.startswith(ENDERMAN_CLS) and not allow_enderman:
        mc.soft_refusal("motor.refused_enderman_look", "gate.enderman.never_look_at_head")
    s = await mc.snap(F3, ObsChannel.DETECTIONS)
    cur = match_detection(s, det) or det
    caps = mc.body.capabilities
    w, h = screen_size(mc)
    tol_deg = max(float(tol_px) * degrees_per_pixel(mc, s), 0.5 * mc.facts.facing_precision)
    use_pixels = bool(caps.aim_at_screen) and cur.center_px is not None
    async with Stepper(mc, need=(F3, ObsChannel.DETECTIONS)) as st:
        for i in range(mc.config.aim_detection_max_steps + 1):
            if use_pixels and cur.center_px is not None:
                dx, dy = cur.center_px[0] - w / 2.0, cur.center_px[1] - h / 2.0
                err = math.hypot(dx, dy)
                done = err <= tol_px
            else:
                if cur.yaw_offset_deg is None or cur.pitch_offset_deg is None:
                    raise fail("motor.target_not_visible", "detection has no angular offsets")
                err = math.hypot(cur.yaw_offset_deg, cur.pitch_offset_deg)
                done = abs(cur.yaw_offset_deg) <= tol_deg and abs(cur.pitch_offset_deg) <= tol_deg
            if done:
                ev = s.detection_evidence(f"{cur.cls} centred (error {err:.2f} {'px' if use_pixels else 'deg'})", after=cur.center_px)
                return MotorResult.success(keep([ev, s.f3_evidence("facing on target")]), data={"steps": i, "error": err, "mode": "pixels" if use_pixels else "angles", "facing": (s.facing.yaw, s.facing.pitch) if s.facing else None})
            if i == mc.config.aim_detection_max_steps:
                break
            if use_pixels and cur.center_px is not None:
                px, py = cur.center_px

                async def act(px: float = px, py: float = py) -> None:
                    await mc.body.aim_at_screen(px, py)
            else:
                yo, po = float(cur.yaw_offset_deg or 0.0), float(cur.pitch_offset_deg or 0.0)

                async def act(yo: float = yo, po: float = po) -> None:
                    await mc.body.look(yo, po, LookMode.REL)

            s = await st.step(act)
            nxt = match_detection(s, cur)
            if nxt is None:
                raise fail("motor.target_not_visible", f"{det.cls} lost after step {i + 1}", evidence=keep([s.detection_evidence(f"{det.cls} not visible")]))
            cur = nxt
    raise fail("motor.aim_not_converged", f"{det.cls} not centred", evidence=keep([s.detection_evidence("detection after aiming")]))


# --- eye alignment ------------------------------------------------------------------------------------------------


_EYE_DONE = frozenset({EyeOutcome.DROPPED, EyeOutcome.SHATTERED})
"""Eye outcomes that end an alignment (UNKNOWN and IN_FLIGHT both mean it may still hover)."""


def _fresh_sample(snap: Snapshot, throw_id: int | None) -> tuple[EyeSample | None, int | None, EyeOutcome | None]:
    e = snap.eye
    if e is None or (throw_id is not None and e.throw_id != throw_id):
        return None, None if e is None else e.throw_id, None if e is None else e.outcome
    if not e.samples:
        return None, e.throw_id, e.outcome
    last = e.samples[-1]
    if snap.tick is not None and last.stamp.tick is not None and last.stamp.tick != snap.tick:
        return None, e.throw_id, e.outcome  # not visible in this capture
    return last, e.throw_id, e.outcome


def horizontal_fov(vfov_deg: float, size: tuple[int, int]) -> float:
    w, h = size
    return math.degrees(2.0 * math.atan(math.tan(math.radians(vfov_deg) / 2.0) * w / h))


async def _acquire_eye(mc: MotorContext, st: Stepper, s: Snapshot, throw_id: int, fov: float, pitches: tuple[float, ...]) -> tuple[Snapshot, EyeSample]:
    """Find the thrown eye when it is not in view: for each search pitch, turn in steps of
    most of the horizontal FOV until a fresh eye sample appears (one full turn per pitch)."""
    f = s.facing
    if f is None:
        raise fail("motor.f3_unreadable", "facing unknown while searching for the eye")
    step = 0.8 * horizontal_fov(fov, screen_size(mc))
    n = int(math.ceil(360.0 / step))
    cur_pitch = f.pitch
    for pitch in pitches:
        d_pitch = pitch - cur_pitch
        for k in range(n):

            async def turn(dy: float = (step if k > 0 else 0.0), dp: float = d_pitch) -> None:
                await mc.body.look(dy, dp, LookMode.REL)

            s = await st.step(turn)
            if s.facing is not None:
                cur_pitch = s.facing.pitch
            d_pitch = 0.0
            sample, tid, outcome = _fresh_sample(s, throw_id)
            if outcome in _EYE_DONE:
                raise fail("motor.eye_finished", f"eye {outcome.value} before it was found")
            if sample is not None:
                return s, sample
    raise fail("motor.eye_not_tracked", "the eye was not found while turning")


async def align_on_eye(
    mc: MotorContext,
    *,
    tol_deg: float | None = None,
    alignment_fov: float | None = None,
    max_steps: int | None = None,
    search_pitches: tuple[float, ...] = (-30.0, -15.0),
) -> MotorResult:
    """Align the crosshair on the hovering eye with move-pause-check; return the F3 yaw and its error.

    When the eye is not in view the primitive first searches for it (at each of
    ``search_pitches``, turning by most of the horizontal FOV per step).

    ``alignment_fov`` defaults to the client profile's alignment FOV (30). When perception
    publishes the FOV and it differs, the primitive refuses (``motor.fov_unverified``) rather
    than measure with the wrong angular resolution; when no FOV is published the result
    says ``fov_verified: False``.
    """
    cfg = mc.config
    tol = float(tol_deg if tol_deg is not None else cfg.eye_align_tol_deg)
    want_fov = float(alignment_fov if alignment_fov is not None else client_profile(mc).fov_alignment)
    s = await mc.snap(F3, ObsChannel.EYE_TRACK)
    fov = s.fov()
    if fov is not None and abs(fov - want_fov) > 0.5:
        raise fail("motor.fov_unverified", f"FOV is {fov:g}, alignment needs {want_fov:g}")
    sample, throw_id, outcome = _fresh_sample(s, None)
    if throw_id is None or outcome in _EYE_DONE:
        raise fail("motor.eye_not_tracked", "no eye of ender in flight")
    steps = max_steps or cfg.eye_align_max_steps
    async with Stepper(mc, need=(F3, ObsChannel.EYE_TRACK)) as st:
        if sample is None:
            s, sample = await _acquire_eye(mc, st, s, throw_id, want_fov, search_pitches)
        eye_rec = s.eye
        best: tuple[float, Snapshot, EyeSample] = (abs(sample.yaw_offset_deg or 1e9), s, sample)
        for i in range(steps + 1):
            yo = sample.yaw_offset_deg
            po = sample.pitch_offset_deg
            if yo is None or po is None:
                raise fail("motor.eye_not_tracked", "eye sample without angular offsets")
            if abs(yo) < best[0]:
                best = (abs(yo), s, sample)
            if abs(yo) <= tol:
                return _eye_result(mc, s, sample, eye_rec, i, fov, want_fov)
            if i == steps:
                break

            async def turn(yo: float = yo, po: float = po) -> None:
                await mc.body.look(yo, po, LookMode.REL)

            s = await st.step(turn)
            nxt, tid, outcome = _fresh_sample(s, throw_id)
            eye_rec = s.eye or eye_rec
            if outcome in _EYE_DONE:
                _, bs, bsample = best
                raise fail(
                    "motor.eye_finished",
                    f"eye {outcome.value} before alignment (best residual {best[0]:.3f} deg)",
                    evidence=keep([bs.f3_evidence("facing at best alignment")]),
                    data={"best_yaw": bs.facing.yaw if bs.facing else None, "best_residual_deg": best[0], "throw_id": throw_id},
                )
            if nxt is None:
                raise fail("motor.eye_not_tracked", "the eye left the view", data={"throw_id": throw_id})
            sample = nxt
    _, bs, bsample = best
    raise fail("motor.aim_not_converged", f"eye residual {best[0]:.3f} deg after {steps} steps", evidence=keep([bs.f3_evidence("facing at best alignment")]), data={"best_yaw": bs.facing.yaw if bs.facing else None, "best_residual_deg": best[0]})


def _eye_result(mc: MotorContext, s: Snapshot, sample: EyeSample, eye_rec: object, steps: int, fov: float | None, want_fov: float) -> MotorResult:
    f = s.facing
    if f is None:
        raise fail("motor.f3_unreadable", "facing unknown at alignment")
    residual = abs(sample.yaw_offset_deg or 0.0)
    q_f3 = mc.facts.facing_precision / math.sqrt(12.0)
    px_deg = (fov if fov is not None else want_fov) / float(screen_size(mc)[1])
    q_px = px_deg / math.sqrt(12.0) if sample.center_px is not None else 0.0
    err = math.sqrt(residual**2 + q_f3**2 + q_px**2)
    thrown_from = getattr(eye_rec, "thrown_from", None)
    ev_f3 = s.f3_evidence(f"aligned on eye: yaw {f.yaw:.1f} (+/- {err:.3f})", after=(f.yaw, f.pitch))
    ev_eye = s.evidence(ObsChannel.EYE_TRACK, EvidenceKind.DETECTION, f"eye residual {residual:.3f} deg", after=sample.yaw_offset_deg)
    return MotorResult.success(
        keep([ev_f3, ev_eye]),
        data={
            "yaw": f.yaw,
            "bearing": wrap_degrees(f.yaw + (sample.yaw_offset_deg or 0.0)),  # the eye's own bearing: F3 yaw + residual
            "pitch": f.pitch,
            "behaviour": getattr(getattr(eye_rec, "behaviour", None), "value", None),
            "error_deg": err,
            "residual_deg": residual,
            "steps": steps,
            "throw_id": getattr(eye_rec, "throw_id", None),
            "thrown_from": (thrown_from.x, thrown_from.y, thrown_from.z) if thrown_from is not None else None,
            "position": (s.position.x, s.position.y, s.position.z) if s.position else None,
            "fov_verified": fov is not None,
        },
    )


async def at_fov(mc: MotorContext, want: float | None, run: Callable[[], Awaitable[MotorResult]]) -> MotorResult:
    """Run ``run()`` with the FOV slider at ``want`` and restore the previous FOV afterwards.

    Only in the pause tier (the options menu pauses the world, so the switch costs no IGT) and
    only when the FOV known to be in force differs; otherwise ``run()`` as it is. The result's
    ``data["fov_switch"]`` records what was done (requested, verified, restored).
    """
    if want is None or not mc.pause_tier or abs(fov_in_force(mc) - float(want)) <= 0.5:
        return await run()
    async with fov_for(mc, int(round(want))) as info:
        r = await run()
    return r.model_copy(update={"data": {**r.data, "fov_switch": dict(info)}}) if hasattr(r, "model_copy") else r


async def align_on_eye_at_fov(mc: MotorContext, *, tol_deg: float | None = None, alignment_fov: float | None = None, **kw: object) -> MotorResult:
    """:func:`align_on_eye` with the slider switched to the alignment FOV (30) and back."""
    want = float(alignment_fov if alignment_fov is not None else client_profile(mc).fov_alignment)
    # align at the FOV actually in force once at_fov is done: ``want`` after a switch, the unchanged
    # FOV (110) in the realtime tier, where the options menu cannot be used
    return await at_fov(mc, want, lambda: align_on_eye(mc, tol_deg=tol_deg, alignment_fov=fov_in_force(mc), **kw))  # type: ignore[arg-type]


# --- sweeps --------------------------------------------------------------------------------------------------------


def entities_rendered(snap: Snapshot) -> float | None:
    """F3 ``E: a/b`` -> a (entities rendered in view): peaks toward a bastion (V09)."""
    f = snap.f3
    return None if f is None or f.entities_rendered is None else float(f.entities_rendered)


def bastion_signal(snap: Snapshot) -> float | None:
    """``b - (M + C)`` from the F3 entity and spawn-cap lines."""
    f = snap.f3
    if f is None:
        return None
    v = f.bastion_signal()
    return None if v is None else float(v)


def pie_slice(name: str) -> ReadFn:
    """Read the percentage of a named Shift+F3 pie-chart slice (e.g. ``mob_spawner``)."""

    def read(snap: Snapshot) -> float | None:
        pie = snap.value(ObsChannel.PIE_CHART)
        if pie is None:
            return None
        e = pie.find(name)
        return None if e is None else (e.pct_of_parent if e.pct_of_parent is not None else e.pct_of_total)

    return read


async def sweep(
    mc: MotorContext,
    read_fn: ReadFn,
    *,
    step_deg: float = 10.0,
    span_deg: float = 360.0,
    fov: float | None = None,
    pitch: float | None = None,
) -> MotorResult:
    """Turn ``span_deg`` clockwise in ``step_deg`` steps (move-pause-check), reading ``read_fn``.

    Returns every (yaw, value) sample and the parabolic-refined peak bearing. ``fov`` is the
    FOV the caller set for the sweep (entity-counter sweeps use the profile's alignment FOV);
    a published FOV that differs fails the sweep, an unpublished one is reported as
    unverified; ``None`` skips the check. A heading that puts a detected enderman under the
    crosshair ends the sweep (camera pitched down, ``motor.refused_enderman_look``).
    """
    if step_deg <= 0 or span_deg <= 0:
        raise ValueError("step and span must be positive")
    s = await mc.snap(F3)
    seen_fov = s.fov()
    if fov is not None and seen_fov is not None and abs(seen_fov - fov) > 0.5:
        raise fail("motor.fov_unverified", f"FOV is {seen_fov:g}, the sweep needs {fov:g}")
    if pitch is not None and s.facing is not None and abs(s.facing.pitch - pitch) > mc.config.aim_tol_deg:
        r = await look_to(mc, Facing(s.facing.yaw, pitch))
        if not r.ok:
            return r
        s = await mc.snap(F3)
    f0 = s.facing
    if f0 is None:
        raise fail("motor.f3_unreadable", "facing unknown at sweep start")
    n = max(1, int(math.ceil(span_deg / step_deg - 1e-9)))
    xs: list[float] = []
    ys: list[float | None] = []
    evid = []
    unwrapped = f0.yaw
    prev_yaw = f0.yaw
    async with Stepper(mc) as st:
        for k in range(n + (0 if span_deg >= 360.0 else 1)):
            if k > 0:

                async def turn() -> None:
                    await mc.body.look(step_deg, 0.0, LookMode.REL)

                s = await st.step(turn)
                if s.facing is None:
                    raise fail("motor.f3_unreadable", "facing unknown during the sweep")
                unwrapped += wrap_degrees(s.facing.yaw - prev_yaw)
                prev_yaw = s.facing.yaw
            if (em := enderman_in_crosshair(mc, s)) is not None:
                await st.finish()
                await _refuse_enderman(mc, s, em, f"at sweep yaw {prev_yaw:.1f}", samples=[(wrap_degrees(x), y) for x, y in zip(xs, ys)])
            v = read_fn(s)
            xs.append(unwrapped)
            ys.append(v)
            if v is not None:
                evid.append(s.f3_evidence(f"sweep yaw {prev_yaw:.1f}: {v:g}"))
    pts = [(x, y) for x, y in zip(xs, ys) if y is not None]
    if not pts:
        raise fail("motor.sweep_no_signal", "no readable value at any heading")
    peak = parabolic_peak([p[0] for p in pts], [p[1] for p in pts])
    assert peak is not None
    best_ev = max(((y, e) for (x, y), e in zip(pts, evid) if e is not None), key=lambda t: t[0], default=(None, None))[1]
    return MotorResult.success(
        keep([best_ev]),
        data={
            "samples": [(wrap_degrees(x), y) for x, y in zip(xs, ys)],
            "peak_yaw": wrap_degrees(peak[0]),
            "peak_value": peak[1],
            "fov_verified": seen_fov is not None,
            "pauses": st.pauses,
        },
    )
