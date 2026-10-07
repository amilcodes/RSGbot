"""F3 fusion and dead reckoning for position, facing and dimension.

Position
    Every fresh F3 ``XYZ`` reading is a *fix*. Between fixes the position is dead
    reckoned from the last accepted fix (the *anchor*): the estimate is the anchor plus
    the recent fix-to-fix HORIZONTAL velocity extrapolated for at most
    ``dr_extrapolation_ticks`` (``y`` is held at the anchor's), and the reported
    horizontal uncertainty radius is a hard bound

        radius = r_fix + v_max * dt + |v_est| * min(dt, horizon)

    where ``v_max`` is the largest movement-speed fact available (times a margin). For
    any true path whose horizontal speed stays under ``v_max`` the true position lies
    within ``radius`` of the estimate (tested). Confidence decays as
    ``exp(-radius / dr_radius_scale_blocks)``; past ``dr_max_ticks`` or
    ``dr_max_radius_blocks`` the position is UNKNOWN. Without any speed fact, dead
    reckoning is disabled (fail closed) and the position is UNKNOWN without F3.

    Vertical: with a fall-speed fact (``dr_vertical_speed_fact_ids``) the vertical
    uncertainty is ``r_fix_y + v_fall * dt``. Without one it is reported only while the
    player was known to be vertically still at the last fixes and the fix is within the
    extrapolation horizon; otherwise it is unbounded (the ``worldmodel.vertical_uncertainty``
    extra is UNKNOWN) and the position reading is capped at LOW_CONFIDENCE, so fall and
    lava-level checks can tell that ``y`` may be far off.

    A fix farther from the prediction than ``radius + jump_tolerance`` (pearl, misread
    digits) is held as a *candidate* and reported LOW_CONFIDENCE; it becomes the anchor
    once a second fix agrees with it, and is dropped if the next fix agrees with the old
    anchor. Discontinuities (dimension change, respawn, loading screen) accept a fix
    immediately and reset the velocity.

Facing
    The last F3 facing, with confidence halving every ``facing_dr_half_life_ticks``
    (the camera can turn at any time), UNKNOWN after ``dr_max_ticks``.

Dimension
    The last F3 dimension. It can only change through a loading screen or a death, so
    the dead-reckoned value is kept (``DEAD_RECKONED``, confidence x
    ``dimension_dr_confidence_factor``) until one of those is seen. A loading screen can
    last a single frame and be missed, so once the F3 channel's ``expire_ticks`` have
    passed without a read the held value is STALE and its confidence halves every
    ``dimension_dr_half_life_ticks``; after ``dimension_dr_max_ticks`` it is UNKNOWN.
    A fix whose dimension differs from the held one without a loading screen is
    *tentative* (LOW_CONFIDENCE, not stored) until confirmed by the model.
"""

import math
from collections import deque
from dataclasses import dataclass, field

from rsg.core.errors import FactNotFound
from rsg.core.knowledge import FactBase
from rsg.core.observation import ObsChannel, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Facing, Vec3
from rsg.core.version import TICKS_PER_SECOND

from .config import WorldModelConfig
from .freshness import age_ticks

BLOCK_ONLY_RADIUS = math.sqrt(0.5)
"""Horizontal radius of the unknown in-block offset when only the F3 ``Block:`` line was read."""

BLOCK_ONLY_VERTICAL_RADIUS = 1.0
"""Vertical uncertainty of a ``Block:``-only fix: the line shows the feet block, y in [b, b+1)."""

SOURCE = "worldmodel"


@dataclass(frozen=True)
class Fix:
    """One F3 position fix."""

    pos: Vec3
    dimension: Dimension | None
    stamp: Stamp
    confidence: float
    provenance: Provenance
    source: str
    radius: float = 0.0  # intrinsic horizontal uncertainty of the fix (block-only reads)
    vradius: float = 0.0  # intrinsic vertical uncertainty of the fix (block-only reads)


@dataclass(frozen=True)
class JumpInfo:
    distance: float
    bound: float
    confirmed: bool


@dataclass(frozen=True)
class PositionEstimate:
    reading: Reading[Vec3]
    radius: float | None  # horizontal uncertainty bound (blocks); None when unknown
    fix_age_ticks: float | None
    accepted_fix: Fix | None = None  # the fix accepted as anchor on this tick, if any
    jump: JumpInfo | None = None
    vertical_radius: float | None = None  # vertical uncertainty (blocks); None when unbounded / unknown
    vertical_detail: str | None = None


def resolve_speed_bound(facts: FactBase, config: WorldModelConfig) -> tuple[float | None, tuple[str, ...]]:
    """Horizontal speed bound in blocks per TICK from the configured movement facts.

    Returns ``(bound, fact_ids_used)``; ``(None, ())`` when no fact is available.
    """
    values: list[float] = []
    used: list[str] = []
    for fid in config.dr_speed_fact_ids:
        if fid not in facts:
            continue
        try:
            v = facts.num(fid)
        except (FactNotFound, TypeError):
            continue
        if v > 0 and math.isfinite(v):
            values.append(v)
            used.append(fid)
    if not values:
        return None, ()
    return max(values) * config.dr_speed_margin / TICKS_PER_SECOND, tuple(used)


def resolve_vertical_speed_bound(facts: FactBase, config: WorldModelConfig) -> tuple[float | None, tuple[str, ...]]:
    """Vertical speed bound in blocks per TICK from the configured fall-speed facts (no margin
    needed: terminal velocity is a hard cap). ``(None, ())`` when no fact is available."""
    values: list[float] = []
    used: list[str] = []
    for fid in config.dr_vertical_speed_fact_ids:
        if fid not in facts:
            continue
        try:
            v = facts.num(fid)
        except (FactNotFound, TypeError):
            continue
        if v > 0 and math.isfinite(v):
            values.append(v)
            used.append(fid)
    if not values:
        return None, ()
    return max(values) / TICKS_PER_SECOND, tuple(used)


def _status_for(confidence: float, threshold: float) -> ReadingStatus:
    return ReadingStatus.OK if confidence >= threshold else ReadingStatus.LOW_CONFIDENCE


def _reading(value: object, confidence: float, provenance: Provenance, stamp: Stamp, source: str, threshold: float, detail: str | None = None) -> Reading:
    c = max(0.0, min(1.0, confidence))
    return Reading(value=value, status=_status_for(c, threshold), confidence=c, provenance=provenance, stamp=stamp, source=source, detail=detail)


class FixHistory:
    """Recent accepted fixes, used to anchor coordinate proposals in time."""

    def __init__(self, keep_ticks: int) -> None:
        self._keep = keep_ticks
        self._fixes: deque[Fix] = deque()

    def add(self, fix: Fix) -> None:
        self._fixes.append(fix)
        while self._fixes and age_ticks(fix.stamp, self._fixes[0].stamp) > self._keep:
            self._fixes.popleft()

    def nearest(self, at: Stamp, window_ticks: float, dimension: Dimension | None = None) -> Fix | None:
        """The fix closest in time to ``at`` within ``window_ticks`` (optionally same dimension)."""
        best: Fix | None = None
        best_dt = math.inf
        for f in self._fixes:
            if dimension is not None and f.dimension is not dimension:
                continue
            dt = abs(age_ticks(at, f.stamp))
            if dt <= window_ticks and dt < best_dt:
                best, best_dt = f, dt
        return best

    def latest(self) -> Fix | None:
        return self._fixes[-1] if self._fixes else None

    def clear(self) -> None:
        self._fixes.clear()


@dataclass
class PositionFusion:
    """Anchor / candidate / velocity state for the player position."""

    config: WorldModelConfig
    speed_per_tick: float | None
    vertical_speed_per_tick: float | None = None
    anchor: Fix | None = None
    prev_anchor: Fix | None = None
    candidate: Fix | None = None
    _velocity: Vec3 | None = field(default=None, init=False)

    # -- state --------------------------------------------------------------------------------------
    def invalidate(self) -> None:
        """Forget everything (death: the respawn position is unrelated to the death point)."""
        self.anchor = None
        self.prev_anchor = None
        self.candidate = None
        self._velocity = None

    def velocity(self) -> Vec3 | None:
        """Blocks per tick from the last two anchors, clamped to the speed bound; None if unknown."""
        return self._velocity

    def _update_velocity(self) -> None:
        self._velocity = None
        a, b = self.prev_anchor, self.anchor
        if a is None or b is None:
            return
        dt = age_ticks(b.stamp, a.stamp)
        if dt <= 0 or dt > self.config.dr_velocity_max_fix_gap_ticks:
            return
        v = (b.pos - a.pos).scale(1.0 / dt)
        h = math.hypot(v.x, v.z)
        if self.speed_per_tick is not None and h > self.speed_per_tick and h > 0:
            k = self.speed_per_tick / h
            v = Vec3(v.x * k, v.y, v.z * k)
        self._velocity = v

    def _accept(self, fix: Fix, *, reset_velocity: bool) -> None:
        self.prev_anchor = None if reset_velocity else self.anchor
        self.anchor = fix
        self.candidate = None
        self._update_velocity()

    # -- prediction -----------------------------------------------------------------------------------
    def predict(self, at: Stamp) -> tuple[Vec3, float] | None:
        """Dead-reckoned (position, horizontal radius) at ``at``; None when not possible."""
        if self.anchor is None or self.speed_per_tick is None:
            return None
        dt = max(0.0, age_ticks(at, self.anchor.stamp))
        v = self._velocity
        horizon = min(dt, float(self.config.dr_extrapolation_ticks))
        if v is not None:
            # horizontal only: y is held (vertical motion is not bounded by a speed fact)
            pos = self.anchor.pos + Vec3(v.x * horizon, 0.0, v.z * horizon)
            v_h = math.hypot(v.x, v.z)
        else:
            pos = self.anchor.pos
            v_h = 0.0
        radius = self.anchor.radius + self.speed_per_tick * dt + v_h * horizon
        return pos, radius

    def vertical(self, at: Stamp) -> tuple[float | None, str]:
        """Vertical uncertainty at ``at`` (None when unbounded) and why."""
        if self.anchor is None:
            return None, "no fix"
        dt = max(0.0, age_ticks(at, self.anchor.stamp))
        if dt == 0:
            return self.anchor.vradius, "fix"
        if self.vertical_speed_per_tick is not None:
            return self.anchor.vradius + self.vertical_speed_per_tick * dt, "fall-speed fact"
        v = self._velocity
        if v is None:
            return None, "vertical motion unknown (no recent fix pair) and no fall-speed fact"
        if abs(v.y) > self.config.dr_vertical_still_blocks_per_tick:
            return None, f"moving vertically ({v.y:+.2f} blocks/tick) at the last fix; no fall-speed fact"
        if dt > self.config.dr_extrapolation_ticks:
            return None, f"last fix {dt:.0f} ticks old (beyond the extrapolation horizon); no fall-speed fact"
        return self.anchor.vradius, "vertically still at the last fixes, within the extrapolation horizon"

    # -- observation ----------------------------------------------------------------------------------
    def observe(self, fix: Fix | None, now: Stamp, *, discontinuity: bool = False) -> PositionEstimate:
        cfg = self.config
        thr = cfg.low_confidence_threshold
        if fix is None:
            return self._dead_reckon(now)
        if self.anchor is None or discontinuity or self.speed_per_tick is None:
            self._accept(fix, reset_velocity=True)
            return self._fix_estimate(fix)
        pred = self.predict(fix.stamp)
        assert pred is not None
        p_pos, p_radius = pred
        dist = fix.pos.horizontal_distance(p_pos)
        bound = p_radius + fix.radius + cfg.jump_tolerance_blocks
        if dist <= bound:
            self._accept(fix, reset_velocity=False)
            return self._fix_estimate(fix)
        cand = self.candidate
        if cand is not None:
            dt_c = max(0.0, age_ticks(fix.stamp, cand.stamp))
            cand_bound = cand.radius + fix.radius + cfg.jump_tolerance_blocks + self.speed_per_tick * dt_c
            if fix.pos.horizontal_distance(cand.pos) <= cand_bound:
                self._accept(fix, reset_velocity=True)
                return self._fix_estimate(fix, jump=JumpInfo(distance=dist, bound=bound, confirmed=True))
        self.candidate = fix
        conf = fix.confidence * cfg.jump_confidence_factor
        reading = Reading(
            value=fix.pos,
            status=ReadingStatus.LOW_CONFIDENCE,
            confidence=max(0.0, min(1.0, conf)),
            provenance=fix.provenance,
            stamp=fix.stamp,
            source=f"{SOURCE}.position<-{fix.source}",
            detail=f"unconfirmed jump of {dist:.1f} blocks (bound {bound:.1f}); awaiting a second fix",
        )
        return PositionEstimate(reading=reading, radius=dist + fix.radius, fix_age_ticks=0.0, jump=JumpInfo(distance=dist, bound=bound, confirmed=False),
                                vertical_radius=None, vertical_detail="unconfirmed jump")

    def _fix_estimate(self, fix: Fix, jump: JumpInfo | None = None) -> PositionEstimate:
        reading = _reading(
            fix.pos,
            fix.confidence,
            fix.provenance,
            fix.stamp,
            f"{SOURCE}.position<-{fix.source}",
            self.config.low_confidence_threshold,
            detail="block-only fix" if fix.radius > 0 else None,
        )
        return PositionEstimate(reading=reading, radius=fix.radius, fix_age_ticks=0.0, accepted_fix=fix, jump=jump,
                                vertical_radius=fix.vradius, vertical_detail="fix")

    def _dead_reckon(self, now: Stamp) -> PositionEstimate:
        cfg = self.config
        src = f"{SOURCE}.position.dead_reckoning"
        if self.anchor is None:
            return PositionEstimate(
                reading=Reading.unknown(provenance=Provenance.DEAD_RECKONED, stamp=now, source=src, detail="no F3 fix yet"),
                radius=None,
                fix_age_ticks=None,
            )
        dt = max(0.0, age_ticks(now, self.anchor.stamp))
        if self.speed_per_tick is None:
            return PositionEstimate(
                reading=Reading.unknown(
                    provenance=Provenance.DEAD_RECKONED, stamp=now, source=src,
                    detail="dead reckoning disabled: no movement-speed fact in the fact base",
                ),
                radius=None,
                fix_age_ticks=dt,
            )
        pred = self.predict(now)
        assert pred is not None
        pos, radius = pred
        if dt > cfg.dr_max_ticks or radius > cfg.dr_max_radius_blocks:
            return PositionEstimate(
                reading=Reading.unknown(
                    provenance=Provenance.DEAD_RECKONED, stamp=now, source=src,
                    detail=f"last fix {dt:.0f} ticks old; uncertainty {radius:.1f} blocks exceeds the bound",
                ),
                radius=None,
                fix_age_ticks=dt,
            )
        conf = self.anchor.confidence * math.exp(-radius / cfg.dr_radius_scale_blocks)
        vr, why = self.vertical(now)
        detail = f"dead reckoned {dt:.0f} ticks from the last F3 fix; radius {radius:.2f} blocks"
        reading = _reading(pos, conf, Provenance.DEAD_RECKONED, now, src, cfg.low_confidence_threshold, detail=detail)
        if vr is None and reading.status is ReadingStatus.OK:
            reading = Reading(
                value=pos, status=ReadingStatus.LOW_CONFIDENCE, confidence=reading.confidence, provenance=Provenance.DEAD_RECKONED,
                stamp=now, source=src, detail=f"{detail}; y unbounded: {why}",
            )
        return PositionEstimate(reading=reading, radius=radius, fix_age_ticks=dt, vertical_radius=vr, vertical_detail=why)


@dataclass
class FacingFusion:
    config: WorldModelConfig
    last: Reading[Facing] | None = None

    def invalidate(self) -> None:
        self.last = None

    def observe(self, facing: Facing | None, f3: Reading | None, now: Stamp) -> Reading[Facing]:
        cfg = self.config
        if facing is not None and f3 is not None:
            r = _reading(facing, f3.confidence, f3.provenance, f3.stamp, f"{SOURCE}.facing<-{f3.source}", cfg.low_confidence_threshold)
            self.last = r
            return r
        src = f"{SOURCE}.facing.dead_reckoning"
        if self.last is None or self.last.value is None:
            return Reading.unknown(provenance=Provenance.DEAD_RECKONED, stamp=now, source=src, detail="no F3 facing yet")
        dt = max(0.0, age_ticks(now, self.last.stamp))
        if dt == 0:
            return self.last
        if dt > cfg.dr_max_ticks:
            return Reading.unknown(provenance=Provenance.DEAD_RECKONED, stamp=now, source=src, detail=f"last F3 facing {dt:.0f} ticks old")
        conf = self.last.confidence * 0.5 ** (dt / cfg.facing_dr_half_life_ticks)
        return _reading(self.last.value, conf, Provenance.DEAD_RECKONED, now, src, cfg.low_confidence_threshold,
                        detail=f"last F3 facing, {dt:.0f} ticks old")


@dataclass
class DimensionFusion:
    config: WorldModelConfig
    last: Reading[Dimension] | None = None
    broken: str | None = None  # why the held dimension may no longer hold (loading screen, death)

    def invalidate(self, reason: str) -> None:
        self.broken = reason

    def observe(self, dimension: Dimension | None, f3: Reading | None, now: Stamp, *, tentative: bool = False) -> Reading[Dimension]:
        """Fuse this tick's F3 dimension. ``tentative``: an unconfirmed change (not stored)."""
        cfg = self.config
        if dimension is not None and f3 is not None and tentative:
            c = max(0.0, min(1.0, f3.confidence * cfg.jump_confidence_factor))
            return Reading(value=dimension, status=ReadingStatus.LOW_CONFIDENCE, confidence=c, provenance=f3.provenance, stamp=f3.stamp,
                           source=f"{SOURCE}.dimension<-{f3.source}", detail="dimension change without a loading screen; awaiting a second fix")
        if dimension is not None and f3 is not None:
            r = _reading(dimension, f3.confidence, f3.provenance, f3.stamp, f"{SOURCE}.dimension<-{f3.source}", cfg.low_confidence_threshold)
            self.last = r
            self.broken = None
            return r
        src = f"{SOURCE}.dimension.dead_reckoning"
        if self.last is None or self.last.value is None:
            return Reading.unknown(provenance=Provenance.DEAD_RECKONED, stamp=now, source=src, detail="no F3 dimension yet")
        if self.broken is not None:
            return Reading.unknown(provenance=Provenance.DEAD_RECKONED, stamp=now, source=src, detail=f"dimension may have changed: {self.broken}")
        dt = max(0.0, age_ticks(now, self.last.stamp))
        if dt == 0:
            return self.last
        if dt > cfg.dimension_dr_max_ticks:
            return Reading.unknown(provenance=Provenance.DEAD_RECKONED, stamp=now, source=src, detail=f"last F3 dimension {dt:.0f} ticks old")
        conf = self.last.confidence * cfg.dimension_dr_confidence_factor
        fresh_window = cfg.freshness_for(ObsChannel.F3).expire_ticks
        if dt <= fresh_window:
            return _reading(self.last.value, conf, Provenance.DEAD_RECKONED, now, src, cfg.low_confidence_threshold,
                            detail="held since the last F3 read; no loading screen or death seen")
        conf *= 0.5 ** ((dt - fresh_window) / cfg.dimension_dr_half_life_ticks)
        return Reading(
            value=self.last.value, status=ReadingStatus.STALE, confidence=max(0.0, min(1.0, conf)), provenance=Provenance.DEAD_RECKONED,
            stamp=now, source=src,
            detail=f"held {dt:.0f} ticks without an F3 read; a missed loading screen cannot be ruled out",
        )

    def reaffirm(self, now: Stamp) -> None:
        """An F3 position fix was accepted this tick without a jump or a loading screen while the
        dimension line itself was not read: no transit happened, so the held dimension is as
        current as that fix (its age restarts; its confidence is kept). Live S1 2026-10-06: over
        snow the F3 dimension line was missed for minutes while XYZ read every frame, the held
        dimension went STALE and every overworld skill failed its dimension precondition."""
        if self.last is None or self.last.value is None or self.broken is not None:
            return
        self.last = self.last.model_copy(update={"stamp": now})

    def held(self) -> Dimension | None:
        """Best dimension guess for bookkeeping (portal pairing, eye throws), ignoring confidence."""
        if self.last is None or self.broken is not None:
            return None
        return self.last.value

    def recent(self, now: Stamp, max_age_ticks: float) -> Dimension | None:
        """The F3 dimension only if read at most ``max_age_ticks`` ago (and not invalidated)."""
        if self.last is None or self.broken is not None:
            return None
        if age_ticks(now, self.last.stamp) > max_age_ticks:
            return None
        return self.last.value
