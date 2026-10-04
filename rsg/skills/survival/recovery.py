"""``survival.death_recovery``: the corpse run within the 5-minute loaded-time window.

Card (docs/MODULES.md, ARCHITECTURE.md section 11):

1. On the death screen, click Respawn (the supervisor normally does it first).
2. Read the latest death point (the world model's DEATH_POINT entry, refreshed by the
   ``worldmodel.death_point`` extra) and classify the cause from the death screen, the
   recorded cause and lava hazards at the point (lava subtitles only when heard on the death
   screen and backed by a lava hazard near the point). A recovered death point is
   ``survival.not_needed``.
3. Lava or void: the items are destroyed. No corpse run: restock from the spare-kit chest
   when one is known nearby (PARTIAL, ``survival.restocked_from_spare_kit``), else FAILED
   ``survival.death_unrecoverable``. An End death belongs to ``endgame.respawn_and_reenter``.
4. Otherwise plan the run (:func:`~rsg.skills.survival.deathplan.plan_corpse_run`): the legs
   that run the despawn clock (a Nether death's clock is frozen while the player walks to the
   Overworld portal) plus the pickup time plus ``corpse_run_margin_s`` must fit in the
   pessimistic ticks remaining (the live figure aged by the view's age, else the recorded
   deadline). Abort if they do not. A ``margin_s`` param can only widen the risk policy's
   ``corpse_run_margin_s``, never narrow it.
5. Travel leg by leg (portal transits verified by the F3 dimension), re-checking the clock
   before every segment with the world model's live figure.
6. At the point, sweep the camera for dropped-item detections and walk over them.
7. Verify with a full inventory read against a baseline read right after the respawn: only
   items GAINED count as recovered, matched against the dropped items recorded at the death.
   Without a record of the dropped items the outcome is UNVERIFIED (what was gained is
   listed), never SUCCEEDED.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Vec3
from rsg.motor.context import F3
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .chests import open_chest, take_items
from .common import collect_items, portal_transit, read_inventory, respawn_if_dead, travel_to
from .deathplan import DEATH_POINT_EXTRA, CorpseRunPlan, DeathPoint, DespawnClock, classify_cause, plan_corpse_run, walk_ticks
from .events import CorpseRunPlanned, ItemsRecovered
from .items import ItemKey, labels, shortfall
from .signals import accepted, portal_pair

NAME = "survival.death_recovery"


class DeathRecoveryParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    restock_if_lost: bool = True
    margin_s: float | None = Field(None, ge=30.0, le=180.0)


async def _restock(run: SurvivalRun, here_dim: Dimension, pos: Vec3) -> dict[ItemKey, int]:
    """Empty the nearest known spare-kit chest in this dimension into the inventory."""
    chests = [e for e in accepted(run.view, CoordKind.SPARE_KIT_CHEST, here_dim) if e.pos.horizontal_distance(pos) <= run.cfg.restock_radius_blocks]
    if not chests:
        return {}
    e = min(chests, key=lambda c: c.pos.horizontal_distance(pos))
    chest = e.pos.block()
    run.require(await travel_to(run, Vec3(chest.x + 0.5, float(chest.y), chest.z + 0.5), tol=2.0))
    await open_chest(run, chest)
    taken = await take_items(run, None)
    r = await run.m.gui.close()
    run.keep(r)
    return taken


def _live_remaining(run: SurvivalRun, death: DeathPoint) -> int | None:
    """The world model's live remaining figure, minus the ticks since the view was built."""
    view = run.view
    r = view.extra(DEATH_POINT_EXTRA)
    v = r.value_or_none() if r is not None else None
    if isinstance(v, dict) and v.get("entry_id") in (None, death.entry_id):
        rem = v.get("despawn_ticks_remaining")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool):
            at = view.clock.igt_ticks
            age = max(0, run.now_tick() - at) if isinstance(at, int) else 0
            return int(rem) - age
    return None


async def _death_recovery(run: SurvivalRun, p: DeathRecoveryParams) -> Outcome:
    cfg = run.cfg
    s0 = await run.snap()
    on_death_screen = s0.dead is True
    screen_info = s0.death if on_death_screen else None  # the death screen's message, read before it goes away
    # subtitles count only when heard on the death screen (after a respawn they are the respawn
    # point's sounds); hazards carry positions and are matched against the death point
    death_subtitles = (s0.subtitles or ()) if on_death_screen else ()
    await respawn_if_dead(run)
    view = await run.fresh_view()
    death = DeathPoint.from_view(view)
    if death is None:
        raise SkillFailure("survival.not_dead_point", "no recorded death point")
    s = await run.snap(F3)
    if s.position is None or s.dimension is None:
        raise SkillFailure("survival.perception_unknown", "position or dimension unknown after the respawn")
    cause, basis = classify_cause(death.cause, screen_info, subtitles=death_subtitles, hazards=s0.hazards or (), death_pos=death.pos)
    if cause is not death.cause:
        death = death.model_copy(update={"cause": cause})
    run.data.update({"cause": cause.value, "cause_basis": basis, "death_dimension": death.dimension.value, "death_point": (death.pos.x, death.pos.y, death.pos.z)})
    policy_margin = run.risk.corpse_run_margin_s
    margin_s = max(p.margin_s, policy_margin) if p.margin_s is not None else policy_margin  # a param only widens it
    ow, np_ = portal_pair(run.view, s.position)
    plan: CorpseRunPlan = plan_corpse_run(
        death,
        s.position,
        s.dimension,
        ow_portal=ow.pos if ow is not None else None,
        nether_portal=np_.pos if np_ is not None else None,
        speed_bps=run.facts.speed_bps("walk"),
        detour=cfg.travel_detour_factor,
        margin_s=margin_s,
        pickup_ticks=cfg.pickup_ticks,
        portal_ticks=cfg.portal_transit_ticks,
        nether_frozen=run.facts.nether_frozen_in_overworld,
        remaining_ticks=_live_remaining(run, death),
        now_tick=run.now_tick(),
    )
    run.publish(
        CorpseRunPlanned(
            feasible=plan.feasible,
            reason=plan.reason,
            cause=cause.value,
            death_dimension=death.dimension.value,
            travel_ticks=plan.travel_ticks,
            clock_ticks=plan.clock_ticks,
            remaining_ticks=plan.remaining_ticks,
            margin_ticks=plan.margin_ticks,
            slack_ticks=plan.slack_ticks,
        )
    )
    run.data.update({"plan": {"feasible": plan.feasible, "reason": plan.reason, "slack_ticks": plan.slack_ticks, "legs": [(leg.kind, leg.dimension.value, leg.ticks, leg.runs_clock) for leg in plan.legs]}})
    if plan.reason == "survival.not_needed":
        raise SkillFailure(plan.reason, plan.detail)
    if not plan.feasible:
        if plan.reason == "survival.death_unrecoverable" and p.restock_if_lost:
            taken = await _restock(run, s.dimension, s.position)
            run.data["restocked"] = labels(taken)
            if taken:
                raise SkillFailure("survival.restocked_from_spare_kit", f"{cause.value} death: items lost; restocked {labels(taken)}", partial=True)
        raise SkillFailure(plan.reason, plan.detail)
    baseline = await read_inventory(run)  # what the player holds before the run (spare kit, pickups)
    clock = DespawnClock(plan.remaining_ticks or 0, death.dimension, nether_frozen=run.facts.nether_frozen_in_overworld, start_tick=run.now_tick())
    speed = run.facts.speed_bps("walk")

    def make_check(leg_index: int):  # noqa: ANN202 - async check callback
        """Before each walked segment: the clock left must still cover the rest of the run (this
        leg from here, the later legs, the pickup) plus half the margin (the plan's estimate
        already carries the detour factor; the full margin was checked at the start)."""
        leg = plan.legs[leg_index]
        later = sum(x.ticks for x in plan.legs[leg_index + 1 :] if x.runs_clock)

        async def check(snap: Snapshot) -> None:
            left = clock.advance(run.now_tick(), snap.dimension, _live_remaining(run, death))
            here = snap.position
            this = 0
            if leg.runs_clock and here is not None:
                this = walk_ticks(here, leg.end, speed_bps=speed, detour=cfg.travel_detour_factor)[1]
            need = this + later + plan.pickup_ticks
            if left - need < plan.margin_ticks // 2:
                raise SkillFailure("survival.corpse_deadline", f"{left} loaded ticks left, about {need} still needed", partial=bool(run.evidence))

        return check

    for i, leg in enumerate(plan.legs):
        last_leg = i == len(plan.legs) - 1
        if leg.kind == "walk":
            try:
                await travel_to(run, leg.end, tol=0.8 if last_leg else 0.4, check=make_check(i))
            except SkillFailure as f:
                # the last few blocks may be refused (lava within the margin of the death spot):
                # close enough, the collection walks to each item it sees (with the same margins)
                s = await run.snap(F3)
                near = s.position is not None and s.dimension is death.dimension and s.position.horizontal_distance(death.pos) <= cfg.collect_radius_blocks
                if not (last_leg and f.reason == "survival.travel_failed" and near):
                    raise
                run.note(f"stopped {s.position.horizontal_distance(death.pos):.1f} blocks short ({f.detail})")
        else:
            await portal_transit(run, leg.start or leg.end, Dimension.NETHER if leg.dimension is Dimension.OVERWORLD else Dimension.OVERWORLD, max_ticks=2 * cfg.portal_transit_ticks)
    await collect_items(run, death.pos)
    counts = await read_inventory(run)
    gained = {k: n - baseline.get(k, 0) for k, n in counts.items() if n > baseline.get(k, 0)}
    expected = death.expected
    run.data["gained"] = labels(gained)
    if not expected:
        # the dropped items were not recorded: what was gained cannot be matched to the corpse
        run.publish(ItemsRecovered(recovered=labels(gained), missing={}, death_entry_id=death.entry_id))
        run.data.update({"recovered": labels(gained), "missing": {}})
        return run.unverified(f"dropped items unrecorded; gained {labels(gained)} at the death point" if gained else "dropped items unrecorded and nothing gained")
    missing = shortfall(expected, gained)
    recovered = {k: min(n, gained.get(k, 0)) for k, n in expected.items() if gained.get(k, 0) > 0}
    run.publish(ItemsRecovered(recovered=labels(recovered), missing=labels(missing), death_entry_id=death.entry_id))
    run.data.update({"recovered": labels(recovered), "missing": labels(missing)})
    if not recovered:
        raise SkillFailure("survival.items_missing", "nothing recovered at the death point", partial=bool(run.evidence))
    if missing:
        raise SkillFailure("survival.items_missing", f"missing {labels(missing)}", partial=True)
    return run.succeeded(f"recovered {sum(recovered.values())} items from the {death.dimension.value} death point")


DEATH_RECOVERY = SurvivalSkill(
    make_spec(NAME, "Corpse run within the 5-minute loaded-time window; lava/void: restock from the spare kit", DeathRecoveryParams, 6000, 12000, tags=("open_chest",), risk=RiskClass.MEDIUM),
    _death_recovery,
)

__all__ = ["DEATH_RECOVERY", "DeathRecoveryParams"]
