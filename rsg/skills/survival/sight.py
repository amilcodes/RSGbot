"""``survival.break_line_of_sight``: step behind the nearest wall for at least a second.

The fortress fallback ("two blazes charging and no potion: break line of sight") and the
general answer to a shooter. Blazes and ghasts need line of sight both to charge and to
fire, so a solid block between the eye and the shooter pauses the volley. The threat response
uses the same steps for skeletons, strays, trident drowned and witches
(:func:`break_line_of_sight` with ``classes``): they too shoot or throw only with line of sight.

Steps:

1. Locate the shooter: the nearest blaze / ghast / fireball detection gives a bearing and an
   estimated position; without one, the 'shoots' subtitle's arrow gives a direction only.
2. Try short steps (1-2 blocks) away from it and sideways behind wall edges. After each step
   look back toward the shooter: cover is verified when no shooter is detected in the frame
   AND the F3 targeted block lies between the eye and the shooter (no targeted block is
   never cover, whatever the range).
3. Hold the covered position for ``cover_hold_s`` (at least 1 s), then verify again.
4. Fallback: the motor reflex wall (two blocks toward the shooter), then hold.

Gate tags ``hide`` and ``shelter``: this breaks line of sight, which the dragon's first perch
forbids (``gate.dragon.first_perch_in_open``).
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Facing, Vec3, seconds_to_ticks, wrap_degrees
from rsg.motor import run_primitive
from rsg.motor.context import F3
from rsg.motor.primitives.aim import look_at_point
from rsg.motor.geometry import bearing_of, estimate_position, nearest
from rsg.motor.reflexes.skills import SHOOTER_PREFIXES, away_from_subtitle
from rsg.motor.reflexes.skills import break_line_of_sight as reflex_wall
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec

NAME = "survival.break_line_of_sight"
SHOOT_SUBTITLES = ("subtitles.entity.blaze.shoot", "subtitles.entity.ghast.shoot", "subtitles.entity.blaze.burn")
"""Blaze and ghast lines (1.16.1 jar keys; the ghast's warning sound shows the "shoots" line)."""
MOB_SHOOTERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "skeleton": (("entity.minecraft.skeleton",), ("subtitles.entity.skeleton.shoot",)),
    "stray": (("entity.minecraft.stray",), ("subtitles.entity.skeleton.shoot",)),
    "drowned": (("entity.minecraft.drowned",), ("subtitles.entity.drowned.shoot",)),
    "witch": (("entity.minecraft.witch",), ("subtitles.entity.witch.throw",)),
}
"""Overworld shooters for the threat response: detection prefixes and attack lines (jar keys)."""


class CoverParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hold_s: float | None = Field(None, ge=1.0, le=10.0)
    classes: tuple[str, ...] = ()
    """Mob classes to hide from (``MOB_SHOOTERS`` keys); empty: blazes, ghasts and fireballs."""


def shooters(s: Snapshot, prefixes: tuple[str, ...] = SHOOTER_PREFIXES) -> list:
    return [d for d in (s.detections or ()) if any(d.cls.startswith(p) for p in prefixes)]


def _prefixes(classes: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not classes:
        return SHOOTER_PREFIXES, SHOOT_SUBTITLES
    pre: list[str] = []
    subs: list[str] = []
    for c in classes:
        p, k = MOB_SHOOTERS.get(c, ((f"entity.minecraft.{c}",), ()))
        pre.extend(p)
        subs.extend(k)
    return tuple(dict.fromkeys(pre)), tuple(dict.fromkeys(subs))


def _subtitle_any(s: Snapshot, keys: tuple[str, ...]):  # noqa: ANN202 - a Subtitle or None
    """The first line showing one of ``keys`` (prefixed or stem form: pixel perception emits stems)."""
    want = set(keys) | {k[len("subtitles.") :] for k in keys if k.startswith("subtitles.")}
    for sub in s.subtitles or ():
        if sub.key in want:
            return sub
    return None


async def covered_from(run: SurvivalRun, target: Vec3, bearing: float, prefixes: tuple[str, ...] = SHOOTER_PREFIXES) -> tuple[bool, Snapshot]:
    """Look toward ``target``: covered only when no shooter shows anywhere in the frame (the
    bearing may be stale: ghasts and blazes move) AND the F3 targeted block sits between the eye
    and the shooter. No targeted block is never cover (fail closed): a shooter beyond the
    targeted-block range may simply be missed by the detector at range."""
    r = await run_primitive(look_at_point(run.mc, target, 3.0, stepping=False))
    if r.ok:
        run.keep(r)
    s = await run.snap(F3)
    if s.detections is None or s.position is None:
        return False, s
    if shooters(s, prefixes):
        return False, s
    tb = s.targeted_block
    if tb is None:
        return False, s
    eye = run.mc.eye(s.position)
    return eye.distance(tb.center()) < eye.distance(target) - 0.5, s


async def _hold(run: SurvivalRun, target: Vec3 | None, bearing: float, hold_ticks: int, prefixes: tuple[str, ...] = SHOOTER_PREFIXES) -> Snapshot:
    waited = 0
    while waited < hold_ticks:
        n = min(10, hold_ticks - waited)
        await run.mc.wait(n)
        waited += n
    if target is None:
        return await run.snap(F3)
    ok, s = await covered_from(run, target, bearing, prefixes)
    if not ok:
        raise SkillFailure("reflex.still_threatened", "the shooter is in view again after holding cover", partial=bool(run.evidence))
    return s


def _cover_evidence(run: SurvivalRun, s: Snapshot, what: str) -> None:
    ev = [s.detection_evidence(f"no shooter in view ({what})")]
    if s.targeted_block is not None:
        ev.append(s.f3_evidence(f"cover block {s.targeted_block_id} at {s.targeted_block}"))
    run.add_evidence(ev)


async def _break_los(run: SurvivalRun, p: CoverParams) -> Outcome:
    return await break_line_of_sight(run, classes=p.classes, hold_s=p.hold_s)


async def break_line_of_sight(run: SurvivalRun, *, classes: tuple[str, ...] = (), hold_s: float | None = None, bearing_hint: float | None = None) -> Outcome:
    """Step behind cover from the shooters of ``classes`` (see the module docstring).
    ``bearing_hint``: the shooter's bearing when it is neither seen nor heard right now (check six)."""
    cfg = run.cfg
    prefixes, sub_keys = _prefixes(tuple(classes))
    hold = seconds_to_ticks(hold_s if hold_s is not None else cfg.cover_hold_s)
    s = await run.snap(F3)
    if s.position is None or s.facing is None:
        raise SkillFailure("motor.f3_unreadable", "position or facing unknown")
    shooter = nearest(shooters(s, prefixes))
    target: Vec3 | None = None
    bearing: float | None = None
    if shooter is not None:
        bearing = bearing_of(s, shooter)
        target = estimate_position(run.mc, s, shooter)
    if bearing is None:
        sub = _subtitle_any(s, sub_keys)
        if sub is None and bearing_hint is not None:
            bearing = bearing_hint
        elif sub is None:
            raise SkillFailure("survival.no_threat", "no shooter visible and no shooting subtitle")
        else:
            away = away_from_subtitle(s, sub.direction)
            if away is None:
                raise SkillFailure("motor.f3_unreadable", "facing unknown")
            bearing = wrap_degrees(away + 180.0)
    origin = s.position
    for off in cfg.cover_headings_deg:
        for step in cfg.cover_step_blocks:
            yaw = math.radians(wrap_degrees(bearing + off))
            spot = Vec3(origin.x - math.sin(yaw) * step, origin.y, origin.z + math.cos(yaw) * step)
            r = await run.m.move.walk_to(spot, 0.3)
            if not r.ok:
                continue
            if target is None:
                # only a sound: verify that nothing is visible toward it from here
                await run.m.aim.look_to(Facing(bearing, 0.0), 5.0, stepping=False)
                s = await run.snap(F3)
                if s.detections is not None and not shooters(s, prefixes) and s.targeted_block is not None:
                    _cover_evidence(run, s, "sound only")
                    s = await _hold(run, None, bearing, hold, prefixes)
                    run.data.update({"cover": (s.position.x, s.position.y, s.position.z) if s.position else None, "method": "step_sound"})
                    return run.succeeded("behind a wall from an unseen shooter")
                continue
            ok, s = await covered_from(run, target, bearing, prefixes)
            if ok:
                _cover_evidence(run, s, f"stepped {step:g} at {off:+.0f} deg")
                s = await _hold(run, target, bearing, hold, prefixes)
                _cover_evidence(run, s, f"after {hold} ticks")
                run.data.update({"cover": (s.position.x, s.position.y, s.position.z) if s.position else None, "method": "step"})
                return run.succeeded(f"behind cover for {hold} ticks")
    # fallback: wall off toward the shooter (the motor reflex knows blazes and ghasts only)
    if classes:
        raise SkillFailure("survival.no_cover", f"no covered spot within {max(cfg.cover_step_blocks):g} blocks", partial=bool(run.evidence), data={"bearing": bearing})
    r = await run_primitive(reflex_wall(run.mc))
    run.keep(r)
    if r.ok:
        run.data.update({"method": "wall", "wall_blocks": r.data.get("wall_blocks")})
        if target is None:
            return run.unverified("walled off toward an unseen shooter")
        s = await _hold(run, target, bearing, hold, prefixes)  # re-verifies the cover after holding it
        _cover_evidence(run, s, "behind the placed wall")
        return run.succeeded("walled off toward the shooter")
    raise SkillFailure("survival.no_cover", f"no covered spot within {max(cfg.cover_step_blocks):g} blocks and no wall ({r.reason})", partial=bool(run.evidence))


BREAK_LINE_OF_SIGHT = SurvivalSkill(
    make_spec(NAME, "Step behind the nearest wall (or wall off) so a blaze or ghast loses sight; hold at least 1 s", CoverParams, 200, 600, tags=("hide", "shelter"), risk=RiskClass.LOW),
    _break_los,
)
