"""Locating the stronghold: long-baseline triangulation, following the eye, re-measuring.

``endgame.triangulate`` (the playbook's method, replacing the rejected 17.5-block sidestep)
    1. throw one (or reuse the throws already in the coordinate book);
    2. walk about 300 blocks across the bearing (the side the Bayesian solver's
       ``suggest_next_throw`` prefers) and throw again;
    3. solve with the M02 solvers (the Bayesian posterior over chunk targets, and the two-ray
       fix as a cross-check), walk to within about 150 blocks of the estimate and throw a third;
    4. walk to the dig spot (chunk-relative 3, 3) of the best chunk and throw a confirming
       eye: digging is allowed only after a throw SINKS there. A rising confirmation re-enters
       the posterior (it rules out every candidate within the sink distance) and the loop
       continues; at most ``max_throws`` (5) throws, and only while the eyes left still fill
       the portal with ``eye_budget_confidence`` (eyes calculator).

``endgame.follow_eye`` (fallback)
    One throw per 200-300 blocks, walking along each bearing, until an eye sinks.

``endgame.remeasure_stronghold`` (fallback of ``exit.bedrock_no_bricks``)
    Climb back to open sky by staircase, then measure again (all earlier throws are kept: they
    point at the same stronghold).

Every throw is recorded (``EYE_THROW``); every solution is proposed as a
``STRONGHOLD_ESTIMATE`` entry (attrs: chunk, dig_at, probability, spread, method, throws).
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rsg.calculators.base import FactReader
from rsg.calculators.eyes import budget_probability
from rsg.calculators.triangulation import BayesianSolver, StrongholdPosterior, ThrowObservation, two_ray
from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.units import Dimension, Facing, Vec3
from rsg.motor.context import F3
from rsg.motor.geometry import Heading, feet_block
from rsg.motor.sense import Snapshot

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import ENDER_EYE, eat_if_needed, hotbar_or_inventory, position, propose, require_dimension, throw_entries
from .events import StrongholdEstimated
from .eyes import ThrowRecord, measure_throw, record_from_entry
from .geometry import bearing_to, dig_spot, point_along
from .travel import _is_tree, travel_overland

NAME_TRIANGULATE = "endgame.triangulate"
NAME_FOLLOW_EYE = "endgame.follow_eye"
NAME_REMEASURE = "endgame.remeasure_stronghold"


# --- shared pieces -------------------------------------------------------------------------------------------


def make_solver(run: EndgameRun) -> BayesianSolver:
    cfg = run.ecfg
    if run.ctx.facts is None:
        raise SkillFailure("core.not_configured", "the solver needs the run's fact base")
    return BayesianSolver(run.ctx.facts, sigma_deg=cfg.solver_sigma_deg, outlier_prob=cfg.solver_outlier_prob)


def book_throws(run: EndgameRun) -> list[ThrowRecord]:
    out = []
    for e in throw_entries(run):
        rec = record_from_entry(e)
        if rec is not None:
            out.append(rec)
    return out


async def _travel_check(run: EndgameRun, snap: Snapshot) -> None:
    """Between legs: eat when hungry (the long walks drain hunger)."""
    if snap.hunger is not None and snap.hunger <= 14:
        await eat_if_needed(run, below_hunger=14)


async def travel(run: EndgameRun, x: float, z: float, *, tol: float = 2.0) -> None:
    async def check(s: Snapshot) -> None:
        h = await run.snap()
        await _travel_check(run, h)

    await travel_overland(run, Vec3(x, 0.0, z), tol=tol, check=check)


async def eyes_left_ok(run: EndgameRun, more_throws: int = 1) -> tuple[bool, int, float]:
    """May another throw be spent? The eyes calculator gives the probability that the eyes held
    still fill the portal after ``more_throws`` throws (each shattering with the fact chance; a
    dropped eye is picked up). The throw is allowed when that probability is at least
    ``eye_budget_confidence``, or when the throw costs at most ``eye_budget_max_loss`` of it
    (a confirmation throw with 11 eyes costs 0.08: the portal may need 12 either way)."""
    eyes = await hotbar_or_inventory(run, ENDER_EYE)
    if eyes < more_throws:
        return False, eyes, 0.0
    if run.ctx.facts is None:
        raise SkillFailure("core.not_configured", "the eye budget needs the run's fact base")
    r = FactReader(run.ctx.facts)
    before = budget_probability(r, eyes, 0)
    after = budget_probability(r, eyes, more_throws)
    ok = after >= run.ecfg.eye_budget_confidence or before - after <= run.ecfg.eye_budget_max_loss
    return ok, eyes, after


def solve(run: EndgameRun, throws: list[ThrowRecord]) -> StrongholdPosterior | None:
    obs: list[ThrowObservation] = [o for o in (t.observation() for t in throws) if o is not None]
    if not obs:
        return None
    try:
        return make_solver(run).posterior(obs, top_k=50)
    except ValueError as exc:
        run.note(f"solver: {exc}")
        return None


def record_estimate(run: EndgameRun, snap: Snapshot, post: StrongholdPosterior, throws: list[ThrowRecord], method: str) -> dict[str, Any]:
    best = post.candidates[0]
    tr = None
    aligned = [t for t in throws if t.yaw is not None]
    if len(aligned) >= 2:
        a, b = aligned[0], aligned[-1]
        assert a.yaw is not None and b.yaw is not None
        fix = two_ray((a.x, a.z), a.yaw, (b.x, b.z), b.yaw, chunk_offset=run.efacts.eye_target_offset)
        if fix.valid and fix.target is not None:
            tr = fix.target
    dig = dig_spot(best.chunk, run.efacts.dig_offset)
    attrs = {
        "chunk": list(best.chunk),
        "target": list(best.target),
        "dig_at": list(dig),
        "probability": round(best.probability, 4),
        "spread_blocks": round(post.spread_blocks, 1),
        "throws": len(throws),
        "method": method,
        "sigma": post.sigma_deg,
        "two_ray": list(tr) if tr else None,
    }
    propose(run, snap, CoordKind.STRONGHOLD_ESTIMATE, Vec3(best.target[0], 0.0, best.target[1]), attrs, confidence=min(0.99, best.probability))
    run.emit(StrongholdEstimated, chunk=best.chunk, target=best.target, dig_at=dig, probability=best.probability, spread_blocks=post.spread_blocks, throws=len(throws), method=method, two_ray=tr)
    return attrs


def sank_near(throws: list[ThrowRecord], target: tuple[float, float], sink: float) -> ThrowRecord | None:
    for t in reversed(throws):
        if t.behaviour == "sinking" and math.hypot(t.x - target[0], t.z - target[1]) <= sink + 1.0:
            return t
    return None


async def clear_view(run: EndgameRun, yaw: float | None, *, tries: int = 3, min_clear_blocks: float = 8.0) -> None:
    """Stand where the view along ``yaw`` (level and a little up) is open for ``min_clear_blocks``:
    a tree or a hillside in front hides the eye. Side-steps a few blocks when it is not."""
    for k in range(tries):
        s, pos = await position(run)
        y = yaw if yaw is not None else (s.facing.yaw if s.facing else 0.0)
        clear = True
        for pitch in (0.0, -12.0):
            r = await run.m.aim.look_to(Facing(y, pitch), tol_deg=2.0, stepping=False)
            if not r.ok:
                return
            s = await run.snap(F3)
            tb = s.targeted_block
            if tb is not None and s.position is not None and math.hypot(tb.x + 0.5 - s.position.x, tb.z + 0.5 - s.position.z) < min_clear_blocks:
                clear = False
                break
        if clear:
            return
        side = 90.0 if k % 2 == 0 else -90.0
        x, z = point_along(pos.x, pos.z, y + side, 5.0 * (1 + k // 2))
        try:
            await travel_overland(run, Vec3(x, 0.0, z), tol=1.0, max_legs=6)
        except SkillFailure as f:
            if f.reason != "endgame.travel_failed":
                raise


async def throw_here(run: EndgameRun, throws: list[ThrowRecord], *, bearing_hint: float | None = None, retries: int = 1) -> ThrowRecord:
    """Measure one throw from a spot with an open view; an eye never seen is retried once a few
    blocks away (budget permitting)."""
    for attempt in range(retries + 1):
        ok, eyes, p = await eyes_left_ok(run, 1)
        if not ok:
            raise SkillFailure("endgame.eye_budget", f"{eyes} eyes held; after another throw the portal fill is {p:.3f}", partial=bool(run.evidence))
        if not await open_sky(run):
            await climb_to_surface(run)
        await clear_view(run, bearing_hint)
        try:
            rec = await measure_throw(run, bearing_hint=bearing_hint)
        except SkillFailure as f:
            if f.reason != "endgame.eye_not_seen" or attempt == retries:
                raise
            s, pos = await position(run)
            x, z = point_along(pos.x, pos.z, (bearing_hint or 0.0) + 90.0, 4.0)
            try:
                await travel_overland(run, Vec3(x, 0.0, z), tol=1.0, max_legs=4)
            except SkillFailure as f2:
                if f2.reason != "endgame.travel_failed":
                    raise
            continue
        throws.append(rec)
        return rec
    raise SkillFailure("endgame.eye_not_seen", "no throw could be measured", partial=bool(run.evidence))  # pragma: no cover


# --- endgame.triangulate ----------------------------------------------------------------------------------------


class TriangulateParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline_blocks: float | None = Field(None, ge=50.0, le=800.0)
    max_throws: int | None = Field(None, ge=2, le=12)
    reuse_book: bool = True


async def run_triangulation(run: EndgameRun, *, baseline: float, max_throws: int, reuse: bool) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    throws: list[ThrowRecord] = book_throws(run) if reuse else []
    start_count = len(throws)
    sink = run.efacts.sink_distance
    if not throws:
        await throw_here(run, throws)
    made = len(throws) - start_count
    for _ in range(max_throws * 3):
        s, pos = await position(run)
        post = solve(run, throws)
        if post is None:
            raise SkillFailure("endgame.no_estimate", "the throws determine no first-ring stronghold", partial=bool(run.evidence))
        attrs = record_estimate(run, s, post, throws, "bayes")
        run.data["estimate"] = attrs
        best = post.candidates[0]
        sank = sank_near(throws, best.target, sink)
        if sank is not None and best.probability >= cfg.confident_probability:
            run.data.update({"throws": [t.as_dict() for t in throws], "dig_at": attrs["dig_at"], "chunk": attrs["chunk"]})
            return run.succeeded(f"eye sank at {sank.x:.0f},{sank.z:.0f}; stronghold chunk {best.chunk} (p {best.probability:.2f}); dig at {attrs['dig_at']}")
        if made >= max_throws:
            break
        aligned = [t for t in throws if t.yaw is not None]
        positions_spread = max((math.hypot(t.x - aligned[0].x, t.z - aligned[0].z) for t in aligned), default=0.0)
        if len(aligned) < 2 or positions_spread < cfg.min_baseline_blocks:
            sug = make_solver(run).suggest_next_throw([o for o in (t.observation() for t in throws) if o is not None], baseline=baseline, posterior=post)
            target = sug.point
            try:
                await travel(run, target[0], target[1])
            except SkillFailure as f:
                if f.reason != "endgame.travel_failed":
                    raise
                s, pos = await position(run)
                moved = math.hypot(pos.x - throws[-1].x, pos.z - throws[-1].z)
                if moved < cfg.min_baseline_blocks:
                    raise
                run.note(f"baseline cut short at {moved:.0f} blocks")
            await throw_here(run, throws, bearing_hint=bearing_to(pos.x, pos.z, *best.target))
            made += 1
            continue
        tx, tz = best.target
        d = math.hypot(tx - pos.x, tz - pos.z)
        if d > cfg.confirm_within_blocks + 10.0 and best.probability < cfg.confident_probability:
            # third throw within ~150 blocks of the estimate
            k = (d - cfg.confirm_within_blocks * 0.8) / d
            wx, wz = pos.x + (tx - pos.x) * k, pos.z + (tz - pos.z) * k
            await travel(run, wx, wz)
            s, pos = await position(run)
            await throw_here(run, throws, bearing_hint=bearing_to(pos.x, pos.z, tx, tz))
            made += 1
            continue
        # go to the dig spot of the best chunk and confirm with a sinking eye
        dx, dz = attrs["dig_at"]
        await travel(run, dx, dz, tol=1.0)
        s, pos = await position(run)
        rec = await throw_here(run, throws, bearing_hint=bearing_to(pos.x, pos.z, tx, tz))
        made += 1
        if rec.behaviour == "sinking":
            continue  # the next solve pins the chunk with the sinking constraint
        if rec.behaviour == "unknown":
            run.note("the confirming eye's behaviour was not seen")
    run.data["throws"] = [t.as_dict() for t in throws]
    raise SkillFailure("endgame.no_sinking_eye", f"{made} throws without a sinking eye at the estimate", partial=bool(run.evidence))


async def _triangulate(run: EndgameRun, p: TriangulateParams) -> Outcome:
    cfg = run.ecfg
    return await run_triangulation(run, baseline=p.baseline_blocks or cfg.baseline_blocks, max_throws=p.max_throws or cfg.max_throws, reuse=p.reuse_book)


TRIANGULATE = EndgameSkill(
    endgame_spec(
        NAME_TRIANGULATE,
        "Triangulate the stronghold: ~300-block baseline, Bayesian solve, third throw within ~150, a sinking eye before digging",
        TriangulateParams,
        24000,
        72000,
        phases=("exit_locate",),
        milestones=("exit.estimate", "exit.eye_sank"),
    ),
    _triangulate,
)


# --- endgame.follow_eye ------------------------------------------------------------------------------------------


class FollowEyeParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    leg_blocks: float | None = Field(None, ge=100.0, le=400.0)
    max_throws: int | None = Field(None, ge=2, le=20)


async def _follow_eye(run: EndgameRun, p: FollowEyeParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    leg = p.leg_blocks or cfg.follow_leg_blocks
    throws: list[ThrowRecord] = []
    sink = run.efacts.sink_distance
    for _ in range(p.max_throws or cfg.follow_max_throws):
        rec = await throw_here(run, throws)
        if rec.behaviour == "sinking":
            s, pos = await position(run)
            known = {t.entry_id for t in throws}
            all_throws = [t for t in book_throws(run) if t.entry_id not in known] + throws
            post = solve(run, all_throws)
            if post is not None:
                attrs = record_estimate(run, s, post, all_throws, "follow")
                run.data["estimate"] = attrs
            run.data["throws"] = [t.as_dict() for t in throws]
            return run.succeeded(f"eye sank after {len(throws)} throws at {rec.x:.0f},{rec.z:.0f}")
        s, pos = await position(run)
        # the target is behind the eye's end: a rising eye is farther than the sink distance
        step = leg if rec.behaviour != "sinking" else sink
        if rec.yaw is None:
            continue  # throw again from here: the bearing was not read
        tx, tz = point_along(pos.x, pos.z, rec.yaw, step)
        await travel(run, tx, tz)
    raise SkillFailure("endgame.no_sinking_eye", f"{len(throws)} throws followed without a sinking eye", partial=bool(run.evidence))


FOLLOW_EYE = EndgameSkill(
    endgame_spec(
        NAME_FOLLOW_EYE,
        "Fallback: follow the eye, one throw per 200-300 blocks, until a thrown eye sinks",
        FollowEyeParams,
        24000,
        96000,
        phases=("exit_locate",),
        milestones=("exit.eye_sank",),
    ),
    _follow_eye,
)


# --- endgame.remeasure_stronghold -------------------------------------------------------------------------------


async def open_sky(run: EndgameRun) -> bool:
    """On the surface: looking straight up shows nothing within the F3 targeted-block range, or
    only a tree (leaves or a trunk: a forest floor is still the surface), or the F3 sky light
    at the head is near full."""
    s = await run.snap(F3)
    yaw = s.facing.yaw if s.facing else 0.0
    r = await run.m.aim.look_to(Facing(yaw, -90.0), tol_deg=1.0, stepping=False)
    if not r.ok:
        return False
    s = await run.snap(F3)
    if s.f3 is None:
        return False
    if s.targeted_block is None or _is_tree(s.targeted_block_id):
        return True
    sky = s.f3.light_sky
    return sky is not None and sky >= 12


async def climb_to_surface(run: EndgameRun, *, max_rounds: int = 30) -> None:
    """Staircase up (never breaking overhead) until open sky is above the head."""
    heading = Heading.NORTH
    for _ in range(max_rounds):
        if await open_sky(run):
            return
        s, pos = await position(run)
        r = run.keep(await run.m.move.staircase_up(feet_block(pos).y + 6, heading, max_steps=6))
        if not r.ok and r.reason not in ("motor.target_reached_partial",):
            if r.reason in ("core.death", "motor.took_damage", "motor.fell"):
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            heading = heading.right  # something in the way: try another direction
    if not await open_sky(run):
        raise SkillFailure("endgame.staircase_failed", "no open sky above after climbing", partial=bool(run.evidence))


class RemeasureParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_throws: int | None = Field(None, ge=1, le=12)


async def _remeasure(run: EndgameRun, p: RemeasureParams) -> Outcome:
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    await climb_to_surface(run)
    s, pos = await position(run)
    throws = book_throws(run)
    await throw_here(run, throws, bearing_hint=None)
    return await run_triangulation(run, baseline=cfg.baseline_blocks, max_throws=(p.max_throws or cfg.max_throws), reuse=True)


REMEASURE = EndgameSkill(
    endgame_spec(
        NAME_REMEASURE,
        "Bedrock without stone bricks: climb back to the surface by staircase and measure another eye",
        RemeasureParams,
        12000,
        72000,
        phases=("exit_locate",),
        milestones=("exit.estimate", "exit.eye_sank"),
    ),
    _remeasure,
)

__all__ = [
    "FOLLOW_EYE",
    "FollowEyeParams",
    "REMEASURE",
    "RemeasureParams",
    "TRIANGULATE",
    "TriangulateParams",
    "book_throws",
    "climb_to_surface",
    "eyes_left_ok",
    "make_solver",
    "open_sky",
    "record_estimate",
    "run_triangulation",
    "sank_near",
    "solve",
]
