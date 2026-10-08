"""Eyes of ender: crafting them and measuring one throw.

``endgame.craft_eyes``
    Reads the full inventory, crafts blaze powder from rods as needed and eyes up to the
    target (14, or 16 when the eyes will be followed). Verified by the crafting-screen counts.

``endgame.throw_and_align`` (one measurement, :func:`measure_throw`)
    1. stand still (F3 position unchanged for a second: a moving throw desyncs the eye);
    2. switch to the alignment FOV (30) through the options screen (pause tier);
    3. throw, then align the crosshair on the hovering eye with move-pause-check
       (``motor.align_on_eye``: ``pause.step_then_pause``; F3+Esc only once V20 is validated);
    4. read the F3 position and yaw (the motor result) and keep the eye in view until its
       behaviour (rising / sinking) and its end (dropped / shattered) are seen;
    5. restore the FOV, pick up a dropped eye (each lost eye costs the budget);
    6. record an ``EYE_THROW`` coordinate entry (attrs: yaw, sigma, behaviour, outcome) and an
       ``endgame.eye_measured`` event.

The yaw's honest error is the solver sigma combined with the alignment's own error estimate
(the residual can only widen it); a FOV that could not be set widens it by the FOV ratio.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.calculators.triangulation import ThrowObservation
from rsg.core.body import LookMode
from rsg.core.evidence import EvidenceKind
from rsg.core.ledger import CoordKind
from rsg.core.observation import EyeBehaviour, EyeOutcome, ObsChannel
from rsg.core.outcome import Outcome
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3, HUD, run_primitive
from rsg.motor.fov import fov_in_force  # no switch possible: align at the FOV still in force (110), not the profile's 30
from rsg.motor.primitives import aim as _aim
from rsg.motor.primitives.blocks import CellState
from rsg.skills.survival.common import collect_items
from rsg.skills.survival.base import DEADLY

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import BLAZE_POWDER, BLAZE_ROD, ENDER_EYE, ENDER_PEARL, inventory_counts, position, propose, require_dimension
from .events import EyeMeasured
from .geometry import point_along
from .memory import memory_for

NAME_CRAFT_EYES = "endgame.craft_eyes"
NAME_THROW_AND_ALIGN = "endgame.throw_and_align"
STILL_TICKS = 20  # one second without moving before a throw (Ninjabrain's desync advice)
SEARCH_PITCHES = (0.0, 12.0, -15.0, -35.0)
"""Pitches the alignment searches when the eye is out of view: level and below first (a sinking
eye ends just under eye level), then above (a rising eye climbs)."""


@dataclass
class ThrowRecord:
    """One measured throw (F3 position and the aligned yaw)."""

    throw_id: int | None
    x: float
    y: float
    z: float
    yaw: float | None  # None: the eye was never aligned on (behaviour-only throw)
    sigma_deg: float
    residual_deg: float | None
    behaviour: str
    outcome: str
    fov_verified: bool
    entry_id: str | None = None
    picked_up: bool = False

    def observation(self) -> ThrowObservation | None:
        """The solver's observation (None for a behaviour-only throw)."""
        if self.yaw is None:
            return None
        beh: Any = self.behaviour if self.behaviour in ("rising", "sinking") else "unknown"
        return ThrowObservation(x=self.x, z=self.z, yaw=self.yaw, sigma_deg=min(45.0, max(1e-3, self.sigma_deg)), behaviour=beh)

    def as_dict(self) -> dict[str, Any]:
        return {
            "throw_id": self.throw_id,
            "position": (self.x, self.y, self.z),
            "yaw": self.yaw,
            "sigma_deg": self.sigma_deg,
            "residual_deg": self.residual_deg,
            "behaviour": self.behaviour,
            "outcome": self.outcome,
            "fov_verified": self.fov_verified,
            "picked_up": self.picked_up,
        }


def record_from_entry(e: Any, *, base_sigma_deg: float = 0.3) -> ThrowRecord | None:
    """A :class:`ThrowRecord` from an EYE_THROW coordinate entry: this module's proposals carry
    ``sigma_deg``; the WorldModel's own records carry ``alignment_error_deg``, added in
    quadrature to ``base_sigma_deg`` (the honest aim error). ``None`` without a yaw or a
    behaviour."""
    a = e.attrs
    yaw = a.get("yaw")
    if not isinstance(yaw, (int, float)) and a.get("behaviour") not in ("rising", "sinking"):
        return None
    sigma = a.get("sigma_deg")
    if not isinstance(sigma, (int, float)):
        err = a.get("alignment_error_deg")
        sigma = math.hypot(base_sigma_deg, float(err)) if isinstance(err, (int, float)) else max(base_sigma_deg, 0.5)
    return ThrowRecord(
        throw_id=a.get("throw_id"),
        x=e.pos.x,
        y=e.pos.y,
        z=e.pos.z,
        yaw=float(yaw) if isinstance(yaw, (int, float)) else None,
        sigma_deg=float(sigma),
        residual_deg=a.get("residual_deg"),
        behaviour=str(a.get("behaviour", "unknown")),
        outcome=str(a.get("outcome", "unknown")),
        fov_verified=bool(a.get("fov_verified", False)),
        entry_id=e.entry_id,
    )


# --- measuring a throw -----------------------------------------------------------------------------------------


def normal_fov(run: EndgameRun) -> int:
    """The FOV restored after an alignment: the config's, else the run's client profile ``fov_normal``."""
    from rsg.motor.fov import client_profile

    v = run.ecfg.normal_fov
    return int(v) if v is not None else int(client_profile(run.mc).fov_normal)


async def _set_fov(run: EndgameRun, value: int) -> bool | None:
    """Set the FOV slider; True verified, False requested but unverified, None not possible here."""
    if not run.mc.pause_tier:
        return None
    r = await run.m.settings.set_fov(value)
    if not r.ok:
        run.note(f"FOV {value}: {r.reason}")
        return None
    run.add_evidence(r.evidence)
    return bool(r.data.get("fov_verified"))


async def _stand_still(run: EndgameRun) -> None:
    await run.mc.release()
    s = await run.mc.settle(STILL_TICKS)
    p0 = s.position
    await run.mc.wait(STILL_TICKS)
    s = await run.snap(F3)
    if p0 is not None and s.position is not None and p0.distance(s.position) > 0.05:
        await run.mc.settle(STILL_TICKS)


async def _look_round_for_eye(run: EndgameRun, yaw0: float) -> bool:
    """Turn right round (quarter turns, level then a little up) looking for an eye in flight;
    True when the eye tracker has one in view."""
    for k in (1, 2, 3):
        for pitch in (0.0, -15.0):
            await run.m.aim.look_to(Facing(wrap_degrees(yaw0 + 90.0 * k), pitch), tol_deg=4.0, stepping=False)
            s = await run.snap(F3, ObsChannel.EYE_TRACK)
            e = s.eye
            if e is not None and e.outcome is EyeOutcome.IN_FLIGHT and e.samples:
                return True
    return False


async def _watch_eye(run: EndgameRun, throw_id: int | None, ticks: int) -> tuple[str, str, Any, tuple[float, float] | None]:
    """Keep the eye in view (relative looks on its offsets) until its behaviour and end are seen.

    Returns (behaviour, outcome, last snapshot, last absolute (yaw, pitch) of the eye)."""
    behaviour, outcome = "unknown", "unknown"
    last_snap = None
    last_dir: tuple[float, float] | None = None
    waited = 0
    while waited <= ticks:
        s = await run.snap(F3, ObsChannel.EYE_TRACK)
        last_snap = s
        e = s.eye
        if e is not None and (throw_id is None or e.throw_id == throw_id):
            if e.behaviour is not EyeBehaviour.UNKNOWN:
                behaviour = e.behaviour.value
            if e.outcome in (EyeOutcome.DROPPED, EyeOutcome.SHATTERED):
                outcome = e.outcome.value
                if behaviour != "unknown":
                    break
            elif e.outcome is EyeOutcome.IN_FLIGHT:
                outcome = "in_flight"
            if e.samples:
                smp = e.samples[-1]
                if s.facing is not None and smp.yaw_offset_deg is not None and smp.pitch_offset_deg is not None:
                    last_dir = (s.facing.yaw + smp.yaw_offset_deg, s.facing.pitch + smp.pitch_offset_deg)
                if smp.yaw_offset_deg is not None and smp.pitch_offset_deg is not None and (abs(smp.yaw_offset_deg) > 2.0 or abs(smp.pitch_offset_deg) > 2.0):
                    await run.mc.ensure_running()
                    await run.ctx.body.look(smp.yaw_offset_deg, smp.pitch_offset_deg, LookMode.REL)
        await run.mc.wait(4)
        waited += 4
    return behaviour, outcome, last_snap, last_dir


def eye_end_point(origin: Vec3, eye_height: float, direction: tuple[float, float], flight: float) -> Vec3:
    """Where a rising eye ended: ``flight`` blocks along the last seen bearing, at the last seen
    elevation (the eye track gives directions only; the flight distance is the fact)."""
    yaw, pitch = direction
    x, z = point_along(origin.x, origin.z, yaw, flight)
    y = origin.y + eye_height - math.tan(math.radians(pitch)) * flight
    return Vec3(x, y, z)


async def _knock_down(run: EndgameRun, end: Vec3) -> bool:
    """An eye caught on a tree above head height: stand beside its column and break the leaves
    under it (bottom up, within reach) so it falls to the ground."""
    col = BlockPos(math.floor(end.x), math.floor(end.y), math.floor(end.z))
    s, feet = await position(run)
    if end.y < feet.y + 1.5:
        return False
    nbrs = [(col.x + dx, col.z + dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))]
    sx, sz = min(nbrs, key=lambda c: math.hypot(c[0] + 0.5 - feet.x, c[1] + 0.5 - feet.z))
    run.keep(await run.m.move.walk_to(Vec3(sx + 0.5, feet.y, sz + 0.5), 0.4))
    s, feet = await position(run)
    broke = False
    for y in range(feet.block().y + 1, min(col.y, feet.block().y + 6) + 1):
        c = BlockPos(col.x, y, col.z)
        for _ in range(3):
            pr = await run.m.blocks.probe(c)
            if pr.state is CellState.OCCLUDED and pr.occluder is not None and pr.block_id is not None and pr.block_id.endswith("_leaves"):
                r = run.keep(await run.m.blocks.break_target(pr.occluder))  # foliage in the way (never overhead: refused)
                if not r.ok:
                    break
                continue
            break
        if pr.state is not CellState.SOLID or pr.block_id is None or not pr.block_id.endswith("_leaves"):
            continue
        r = run.keep(await run.m.blocks.break_target(c))
        if r.ok:
            broke = True
            await run.mc.wait(12)
    return broke


async def _pick_up(run: EndgameRun, origin: Vec3, yaw: float, end: Vec3 | None = None) -> bool:
    """Walk to where the dropped eye fell (about the flight distance along the bearing) and pick it
    up; an eye caught on leaves above head height is knocked down first."""
    s = await run.snap(HUD)
    before = s.hotbar_count(ENDER_EYE, any_variant=True)
    flight = run.efacts.eye_flight_distance
    center_xz = point_along(origin.x, origin.z, yaw, flight)
    center = Vec3(center_xz[0], origin.y, center_xz[1])
    radius = run.ecfg.eye_pickup_radius_blocks + flight / 2.0
    for attempt in range(2):
        try:
            await collect_items(run, center, radius=radius, rounds=3, wanted=frozenset({ENDER_EYE}))
        except SkillFailure as f:
            if f.reason in DEADLY:
                raise
            run.note(f"eye pickup: {f.reason}")
        s = await run.snap(HUD)
        after = s.hotbar_count(ENDER_EYE, any_variant=True)
        if before is not None and after is not None and after > before:
            run.add_evidence([s.hud_evidence(f"{ENDER_EYE}: {before} -> {after} (picked up)", before=before, after=after, kind=EvidenceKind.INVENTORY_READ)])
            return True
        if attempt == 0 and (end is None or not await _knock_down(run, end)):
            break
        if end is not None:
            center = Vec3(end.x, origin.y, end.z)
    return False


async def _prepare_precise(run: EndgameRun) -> Any:
    """``EndgameConfig.precise_eye``: anchor the exact yaw ledger before the throw (None = unavailable)."""
    from .precise_eye import PreciseEye

    f3c = None
    if run.ecfg.precise_f3c:
        from .f3c_reader import AppKitClipboard, F3CReader

        try:
            f3c = F3CReader(run.ctx.body, AppKitClipboard(), enabled=True)
        except Exception as e:  # noqa: BLE001 - no pasteboard: the F3 probes anchor instead
            run.note(f"F3+C reader unavailable: {e}")
    return await PreciseEye.prepare(run, f3c=f3c)


async def measure_throw(run: EndgameRun, *, bearing_hint: float | None = None, pickup: bool | None = None) -> ThrowRecord:
    """Throw one eye and measure it (module docstring). Raises :class:`SkillFailure` on failure."""
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    s = await run.snap(HUD)
    if not s.hotbar_count(ENDER_EYE, any_variant=True):
        counts = await inventory_counts(run)
        if counts.get(ENDER_EYE, 0) <= 0:
            raise SkillFailure("endgame.missing_items", "no eye of ender carried")
    await _stand_still(run)
    fov_state = await _set_fov(run, cfg.alignment_fov)
    try:
        s, pos = await position(run)
        yaw0 = bearing_hint if bearing_hint is not None else (s.facing.yaw if s.facing else 0.0)
        run.keep(await run.m.aim.look_to(Facing(yaw0, cfg.throw_pitch_deg), tol_deg=2.0, stepping=False))
        precise = await _prepare_precise(run) if cfg.precise_eye and fov_state else None  # flag OFF by default
        r = run.require(await run.m.items.throw(ENDER_EYE))
        throw_id = r.data.get("throw_id")
        pm = await precise.measure(throw_id, frames=cfg.precise_frames, centre_tol_deg=cfg.precise_centre_tol_deg) if precise is not None else None
        a = await run_primitive(_aim.align_on_eye(run.mc, alignment_fov=cfg.alignment_fov if fov_state is not None else fov_in_force(run.mc), search_pitches=SEARCH_PITCHES))
        run.keep(a)
        if not a.ok and a.reason == "motor.eye_not_tracked" and await _look_round_for_eye(run, yaw0):
            # the eye flew out of the view it was thrown in (the stronghold is behind or beside
            # the camera): found by a look round while it hovers, then aligned on
            a = await run_primitive(_aim.align_on_eye(run.mc, alignment_fov=cfg.alignment_fov if fov_state is not None else fov_in_force(run.mc), search_pitches=SEARCH_PITCHES))
            run.keep(a)
        yaw: float | None
        frm: Any = None
        residual: Any = None
        err = 0.0
        behaviour = "unknown"
        if a.ok:
            yaw = float(a.data["yaw"])
            err = float(a.data.get("error_deg") or 0.0)
            residual = a.data.get("residual_deg")
            behaviour = str(a.data.get("behaviour") or "unknown")
            frm = a.data.get("thrown_from") or a.data.get("position")
        elif a.reason in ("motor.eye_finished", "motor.aim_not_converged") and isinstance(a.data.get("best_yaw"), (int, float)):
            yaw = float(a.data["best_yaw"])
            err = float(a.data.get("best_residual_deg") or 1.0)
            residual = err
            run.note(f"alignment stopped early ({a.reason}); best residual {err:.2f} deg")
        else:
            yaw = None
            run.note(f"no alignment ({a.reason}); behaviour only")
            await run.m.aim.look_to(Facing(yaw0, 8.0), tol_deg=3.0, stepping=False)
        if pm is not None:  # the precise bearing replaces the aligned yaw; the alignment stays as a cross-check
            run.note(f"precise eye: {pm.bearing_deg:.4f} (sigma {pm.sigma_deg:.4f}) vs aligned {'none' if yaw is None else f'{yaw:.2f}'}")
            run.data.setdefault("precise_eye", []).append({"bearing": pm.bearing_deg, "sigma": pm.sigma_deg, "aligned_yaw": yaw, "components": pm.components})
            yaw, err, residual = wrap_degrees(pm.bearing_deg), pm.sigma_deg, None
        beh2, outcome, last, last_dir = await _watch_eye(run, throw_id, cfg.watch_after_align_ticks)
        if beh2 != "unknown":
            behaviour = beh2
        if last is not None:
            run.add_evidence([last.evidence(ObsChannel.EYE_TRACK, EvidenceKind.DETECTION, f"eye {throw_id}: {behaviour}, {outcome}")])
        if yaw is None and behaviour == "unknown":
            raise SkillFailure("endgame.eye_not_seen", f"{a.reason}: {a.detail}", partial=bool(run.evidence))
    finally:
        if fov_state is not None:
            await _set_fov(run, normal_fov(run))
    origin = Vec3(float(frm[0]), float(frm[1]), float(frm[2])) if frm else pos
    sigma = math.hypot(cfg.solver_sigma_deg, err) if pm is None else err
    if fov_state is None:
        sigma *= max(1.0, normal_fov(run) / cfg.alignment_fov)
    rec = ThrowRecord(throw_id, origin.x, origin.y, origin.z, yaw, sigma, residual if isinstance(residual, (int, float)) else None, behaviour, outcome, bool(fov_state))
    s = await run.snap(F3)
    rec.entry_id = propose(run, s, CoordKind.EYE_THROW, origin, {"yaw": yaw, "sigma_deg": sigma, "behaviour": behaviour, "outcome": outcome, "throw_id": throw_id, "residual_deg": rec.residual_deg, "fov_verified": rec.fov_verified})
    memory_for(run).add_throw(rec)
    run.emit(EyeMeasured, throw_id=throw_id, position=(origin.x, origin.y, origin.z), yaw=yaw, sigma_deg=sigma, residual_deg=rec.residual_deg, behaviour=behaviour, outcome=outcome, fov_verified=rec.fov_verified)
    if outcome == "dropped" and (cfg.pickup_dropped_eyes if pickup is None else pickup):
        end = eye_end_point(origin, run.mc.facts.eye_height, last_dir, run.efacts.eye_flight_distance) if last_dir is not None and behaviour == "rising" else None
        rec.picked_up = await _pick_up(run, origin, yaw if yaw is not None else yaw0, end)
    return rec


# --- endgame.throw_and_align -------------------------------------------------------------------------------------


class ThrowParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bearing_hint: float | None = Field(None, ge=-180.0, le=180.0)
    pickup: bool | None = None


async def _throw_and_align(run: EndgameRun, p: ThrowParams) -> Outcome:
    rec = await measure_throw(run, bearing_hint=p.bearing_hint, pickup=p.pickup)
    run.data["throw"] = rec.as_dict()
    if rec.outcome == "shattered":
        run.note("the eye shattered (bearing kept)")
    yaw = f"yaw {rec.yaw:.2f} (sigma {rec.sigma_deg:.2f})" if rec.yaw is not None else "no yaw (not aligned)"
    return run.succeeded(f"{yaw} from {rec.x:.1f},{rec.z:.1f}; {rec.behaviour}, {rec.outcome}")


THROW_AND_ALIGN = EndgameSkill(
    endgame_spec(
        NAME_THROW_AND_ALIGN,
        "Throw an eye of ender, align on it at FOV 30 (move-pause-check), read the F3 yaw and record the throw",
        ThrowParams,
        900,
        3000,
        phases=("exit_locate",),
        milestones=(),
        dimension=Dimension.OVERWORLD,
    ),
    _throw_and_align,
)


# --- endgame.craft_eyes ------------------------------------------------------------------------------------------


class CraftEyesParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target: int | None = Field(None, ge=1, le=64)
    following: bool = False


def plan_eye_craft(counts: dict[str, int], target: int, powder_per_rod: int) -> tuple[int, int, int]:
    """(rods to grind, eyes to craft, eyes short of the target) from inventory counts."""
    have = counts.get(ENDER_EYE, 0)
    need = max(0, target - have)
    pearls = counts.get(ENDER_PEARL, 0)
    powder = counts.get(BLAZE_POWDER, 0)
    rods = counts.get(BLAZE_ROD, 0)
    eyes = min(need, pearls, powder + rods * powder_per_rod)
    powder_short = max(0, eyes - powder)
    grind = -(-powder_short // powder_per_rod) if powder_short else 0
    return min(grind, rods), eyes, need - eyes


async def _craft_eyes(run: EndgameRun, p: CraftEyesParams) -> Outcome:
    cfg = run.ecfg
    target = p.target if p.target is not None else (cfg.eyes_target_following if p.following else cfg.eyes_target)
    counts = await inventory_counts(run)
    grind, eyes, short = plan_eye_craft(counts, target, run.efacts.eyes_per_rod)
    run.data.update({"target": target, "had": counts.get(ENDER_EYE, 0), "grind_rods": grind, "craft": eyes, "short": short})
    if eyes == 0 and short == 0:
        return run.succeeded(f"already {counts.get(ENDER_EYE, 0)} eyes (target {target})")
    if grind:
        run.require(await run.m.gui.craft(BLAZE_POWDER, grind * run.efacts.eyes_per_rod))
    if eyes:
        run.require(await run.m.gui.craft(ENDER_EYE, eyes))
    after = await inventory_counts(run)
    run.data["eyes"] = after.get(ENDER_EYE, 0)
    if after.get(ENDER_EYE, 0) < target:
        raise SkillFailure("endgame.craft_short", f"{after.get(ENDER_EYE, 0)} eyes of {target} (pearls or powder short)", partial=True)
    return run.succeeded(f"{after.get(ENDER_EYE, 0)} eyes (target {target})")


CRAFT_EYES = EndgameSkill(
    endgame_spec(
        NAME_CRAFT_EYES,
        "Craft blaze powder and eyes of ender up to 14 (16 when following eyes), verified by the screen counts",
        CraftEyesParams,
        600,
        2400,
        milestones=("exit.eyes_crafted",),
    ),
    _craft_eyes,
)

__all__ = [
    "CRAFT_EYES",
    "CraftEyesParams",
    "THROW_AND_ALIGN",
    "ThrowParams",
    "ThrowRecord",
    "measure_throw",
    "plan_eye_craft",
    "record_from_entry",
]
