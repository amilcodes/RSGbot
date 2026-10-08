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
from rsg.skills.survival.base import DEADLY

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import ENDER_EYE, eat_if_needed, excluded_chunks, hotbar_or_inventory, position, propose, require_dimension, throw_entries
from .events import StrongholdEstimated
from .eyes import ThrowRecord, measure_throw, record_from_entry
from .geometry import angle_between, bearing_to, dig_spot, point_along
from .memory import memory_for
from .travel import _is_tree, travel_overland

NAME_TRIANGULATE = "endgame.triangulate"
NAME_FOLLOW_EYE = "endgame.follow_eye"
NAME_REMEASURE = "endgame.remeasure_stronghold"


# --- shared pieces -------------------------------------------------------------------------------------------

TRAVEL_TAGS = ("unsneaked_move_near_edge",)
"""The overland traveller takes measured drops (planning fall damage within the budget) by an
unsneaked step off the edge: ``gate.edge.sneak_near_edge`` may withhold these skills."""


def make_solver(run: EndgameRun) -> BayesianSolver:
    cfg = run.ecfg
    if run.ctx.facts is None:
        raise SkillFailure("core.not_configured", "the solver needs the run's fact base")
    # precise throws (flag precise_eye) carry their own small sigma; the floor drops only for them
    floor = cfg.precise_min_sigma_deg if cfg.precise_eye else None
    return BayesianSolver(run.ctx.facts, sigma_deg=cfg.solver_sigma_deg, outlier_prob=cfg.solver_outlier_prob, min_sigma_deg=floor)


def book_throws(run: EndgameRun) -> list[ThrowRecord]:
    """Every throw of this run, oldest first: this run's memory (the aligned yaw and its honest
    sigma) merged with the coordinate book (the WorldModel's records and earlier proposals),
    one record per throw id, the memory's first."""
    mem = memory_for(run)
    out: list[ThrowRecord] = list(mem.throws.values())
    ids = {t.throw_id for t in out if t.throw_id is not None}
    for e in throw_entries(run):
        rec = record_from_entry(e, base_sigma_deg=run.ecfg.solver_sigma_deg)
        if rec is None or (rec.throw_id is not None and rec.throw_id in ids):
            continue
        if rec.throw_id is None and any(abs(t.x - rec.x) < 1e-6 and abs(t.z - rec.z) < 1e-6 and t.yaw == rec.yaw for t in out):
            continue
        out.append(rec)
        if rec.throw_id is not None:
            ids.add(rec.throw_id)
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


def drop_excluded(post: StrongholdPosterior, excluded: set[tuple[int, int]]) -> StrongholdPosterior | None:
    """The posterior without the candidates in ``excluded`` chunks (dug to bedrock without
    stone bricks), renormalised over the remaining mass; ``None`` when nothing remains."""
    if not excluded:
        return post
    gone = sum(c.probability for c in post.candidates if c.chunk in excluded)
    keep = [c for c in post.candidates if c.chunk not in excluded]
    if not keep or gone >= 1.0 - 1e-12:
        return None
    scale = 1.0 / (1.0 - gone)
    cands = tuple(c.model_copy(update={"probability": c.probability * scale}) for c in keep)
    return post.model_copy(update={"candidates": cands, "map_probability": cands[0].probability, "warnings": (*post.warnings, f"chunks {sorted(excluded)} excluded (bedrock without stone bricks)")})


def solve(run: EndgameRun, throws: list[ThrowRecord]) -> StrongholdPosterior | None:
    """The Bayesian posterior over the aligned throws, without excluded chunks."""
    obs: list[ThrowObservation] = [o for o in (t.observation() for t in throws) if o is not None]
    if not obs:
        return None
    try:
        post = make_solver(run).posterior(obs, top_k=50)
    except ValueError as exc:
        run.note(f"solver: {exc}")
        return None
    return drop_excluded(post, excluded_chunks(run))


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


def throw_key(t: ThrowRecord) -> tuple[float, float, float | None, str]:
    """Identity of a throw across the memory and the coordinate book (place, yaw, behaviour)."""
    return (round(t.x, 2), round(t.z, 2), None if t.yaw is None else round(t.yaw, 3), t.behaviour)


def sank_near(throws: list[ThrowRecord], target: tuple[float, float], sink: float, *, stale: set[tuple[float, float, float | None, str]] | frozenset = frozenset()) -> ThrowRecord | None:
    """The latest throw that sank within the sink distance of ``target`` (throws whose
    :func:`throw_key` is in ``stale`` never confirm: they were made before a miss)."""
    for t in reversed(throws):
        if t.behaviour == "sinking" and throw_key(t) not in stale and math.hypot(t.x - target[0], t.z - target[1]) <= sink + 1.0:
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


async def run_triangulation(run: EndgameRun, *, baseline: float, max_throws: int, reuse: bool, stale: set[tuple[float, float, float | None, str]] | frozenset = frozenset(), made: int = 0) -> Outcome:
    """The measurement loop (module docstring). ``stale``: keys of throws that may not confirm
    a dig (a re-measure after a miss needs a fresh sinking eye); ``made``: throws this call
    already spent (the budget counts them)."""
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    throws: list[ThrowRecord] = book_throws(run) if reuse else []
    sink = run.efacts.sink_distance
    # a bearing is needed before anything can be solved: a behaviour-only throw is not one
    while not any(t.yaw is not None for t in throws) and made < max_throws:
        await throw_here(run, throws)
        made += 1
    for _ in range(max_throws * 3):
        s, pos = await position(run)
        post = solve(run, throws)
        if post is None:
            raise SkillFailure("endgame.no_estimate", "the throws determine no first-ring stronghold (outside the excluded chunks)", partial=bool(run.evidence))
        attrs = record_estimate(run, s, post, throws, "bayes")
        run.data["estimate"] = attrs
        best = post.candidates[0]
        sank = sank_near(throws, best.target, sink, stale=stale)
        if sank is not None and best.probability >= cfg.confident_probability:
            run.data.update({"throws": [t.as_dict() for t in throws], "dig_at": attrs["dig_at"], "chunk": attrs["chunk"]})
            return run.succeeded(f"eye sank at {sank.x:.0f},{sank.z:.0f}; stronghold chunk {best.chunk} (p {best.probability:.2f}); dig at {attrs['dig_at']}")
        if made >= max_throws:
            break
        aligned = [t for t in throws if t.yaw is not None]
        positions_spread = max((math.hypot(t.x - aligned[0].x, t.z - aligned[0].z) for t in aligned), default=0.0)
        precise = cfg.precise_eye and bool(aligned) and all(t.sigma_deg <= cfg.precise_max_sigma_deg for t in aligned)
        min_base = cfg.precise_baseline_blocks if precise else cfg.min_baseline_blocks
        if len(aligned) < 2 or positions_spread < min_base:
            sug = make_solver(run).suggest_next_throw([o for o in (t.observation() for t in throws) if o is not None], baseline=cfg.precise_baseline_blocks if precise else baseline, posterior=post)
            target = sug.point
            try:
                await travel(run, target[0], target[1])
            except SkillFailure as f:
                if f.reason != "endgame.travel_failed":
                    raise
                s, pos = await position(run)
                moved = math.hypot(pos.x - throws[-1].x, pos.z - throws[-1].z)
                if moved < min_base:
                    raise
                run.note(f"baseline cut short at {moved:.0f} blocks")
            s, pos = await position(run)  # where the baseline walk ended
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
        tags=TRAVEL_TAGS,
        phases=("exit_locate",),
        milestones=("exit.estimate", "exit.eye_sank"),
        dimension=Dimension.OVERWORLD,
    ),
    _triangulate,
)


# --- endgame.follow_eye ------------------------------------------------------------------------------------------


class FollowEyeParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    leg_blocks: float | None = Field(None, ge=100.0, le=400.0)
    max_throws: int | None = Field(None, ge=2, le=20)


async def _follow_eye(run: EndgameRun, p: FollowEyeParams) -> Outcome:
    """Follow the eye: throw, walk one leg (200-300 blocks) along the bearing, throw again,
    until a thrown eye sinks. The throws so far also feed the Bayesian solver: once its best
    chunk is likely, the walk goes straight to that chunk's eye target instead of a full leg,
    and a bearing that turned round (the stronghold was passed) halves the leg."""
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    leg = p.leg_blocks or cfg.follow_leg_blocks
    throws: list[ThrowRecord] = []
    bearing: float | None = next((t.yaw for t in reversed(book_throws(run)) if t.yaw is not None), None)
    for _ in range(p.max_throws or cfg.follow_max_throws):
        prev = bearing
        rec = await throw_here(run, throws, bearing_hint=bearing)
        if rec.yaw is not None:
            bearing = rec.yaw
        s, pos = await position(run)
        # the run memory already holds this call's throws (the same objects): one record each
        base = book_throws(run)
        all_throws = base + [t for t in throws if not any(t is b for b in base)]
        if rec.behaviour == "sinking":
            post = solve(run, all_throws)
            if post is not None:
                attrs = record_estimate(run, s, post, all_throws, "follow")
                run.data["estimate"] = attrs
            run.data["throws"] = [t.as_dict() for t in throws]
            return run.succeeded(f"eye sank after {len(throws)} throws at {rec.x:.0f},{rec.z:.0f}")
        if bearing is None:
            continue  # throw again from here: no bearing read yet
        if prev is not None and angle_between(bearing, prev) > 90.0:
            leg = max(run.efacts.sink_distance, leg / 2.0)
        post = solve(run, all_throws) if sum(1 for t in all_throws if t.yaw is not None) >= 2 else None
        if post is not None and post.candidates and post.candidates[0].probability >= 0.5:
            tx, tz = post.candidates[0].target
            if math.hypot(tx - pos.x, tz - pos.z) <= leg * 1.5:
                record_estimate(run, s, post, all_throws, "follow")
                await travel(run, tx, tz, tol=2.0)
                continue
        tx, tz = point_along(pos.x, pos.z, bearing, leg)
        await travel(run, tx, tz)
    raise SkillFailure("endgame.no_sinking_eye", f"{len(throws)} throws followed without a sinking eye", partial=bool(run.evidence))


FOLLOW_EYE = EndgameSkill(
    endgame_spec(
        NAME_FOLLOW_EYE,
        "Fallback: follow the eye, one throw per 200-300 blocks, until a thrown eye sinks",
        FollowEyeParams,
        24000,
        96000,
        tags=TRAVEL_TAGS,
        phases=("exit_locate",),
        milestones=("exit.eye_sank",),
        dimension=Dimension.OVERWORLD,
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
            if r.reason in DEADLY:
                raise SkillFailure.from_motor(r, partial=bool(run.evidence))
            heading = heading.right  # something in the way: try another direction
    if not await open_sky(run):
        raise SkillFailure("endgame.staircase_failed", "no open sky above after climbing", partial=bool(run.evidence))


class RemeasureParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_throws: int | None = Field(None, ge=1, le=12)


async def _remeasure(run: EndgameRun, p: RemeasureParams) -> Outcome:
    """Climb out, then measure again with every earlier bearing kept, but: chunks dug to bedrock
    without bricks are out of the posterior (:func:`drop_excluded`), and no throw made before
    this call may confirm the next dig (a fresh eye must sink at the new estimate)."""
    cfg = run.ecfg
    await require_dimension(run, Dimension.OVERWORLD)
    await climb_to_surface(run)
    s, pos = await position(run)
    throws = book_throws(run)
    stale = {throw_key(t) for t in throws}
    run.data["excluded_chunks"] = sorted(excluded_chunks(run))
    await throw_here(run, throws, bearing_hint=None)
    return await run_triangulation(run, baseline=cfg.baseline_blocks, max_throws=(p.max_throws or cfg.max_throws), reuse=True, stale=stale, made=1)


REMEASURE = EndgameSkill(
    endgame_spec(
        NAME_REMEASURE,
        "Bedrock without stone bricks: climb back to the surface by staircase and measure another eye",
        RemeasureParams,
        12000,
        72000,
        tags=TRAVEL_TAGS,
        phases=("exit_locate",),
        milestones=("exit.estimate", "exit.eye_sank"),
        dimension=Dimension.OVERWORLD,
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
    "TRAVEL_TAGS",
    "book_throws",
    "drop_excluded",
    "throw_key",
    "climb_to_surface",
    "eyes_left_ok",
    "make_solver",
    "open_sky",
    "record_estimate",
    "run_triangulation",
    "sank_near",
    "solve",
]
