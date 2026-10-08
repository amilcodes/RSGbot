"""``survival.eat`` (INV-E): eat to the risk policy's pre-fight hunger, one verified item at a time.

Card (docs/MODULES.md):

* Entry: hunger 17 or below with health not full, or before any fight.
* Steps: pick the highest-saturation safe food (``rsg.knowledge.foods.FoodTable`` through the
  motor ``eat`` primitive) and eat until hunger is at least ``pre_fight_min_hunger`` (never
  below the regeneration threshold fact ``food.regen_min_hunger``).
* Exit: the HUD hunger rise is the evidence.
* Abort: a hostile within 3 blocks (``SurvivalConfig.eat_abort_hostile_blocks``), or an
  unknown detection channel (the hostile check cannot run: ``survival.perception_unknown``).
* Fallback: retreat from it (the motor reflex ``retreat``), then eat.

Each item is eaten separately so the hostile check runs between items (a 1.6 s eat is a
long time with a zombie in reach). Missing food facts raise ``NotConfigured`` (UNAVAILABLE),
never a guessed food.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.observation import ObsChannel
from rsg.core.units import wrap_degrees
from rsg.motor.context import HUD
from rsg.motor.reflexes import retreat
from rsg.motor.geometry import bearing_of, estimate_position, nearest
from rsg.motor.reflexes.skills import look_back, retreat_from
from rsg.motor.sense import Snapshot

from .base import SkillFailure, SurvivalRun, SurvivalSkill, make_spec
from .common import threats_within

NAME = "survival.eat"
DETECTIONS = ObsChannel.DETECTIONS


class EatParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    before_fight: bool = False
    target_hunger: int | None = Field(None, ge=1, le=20)
    food: str | None = None
    allow_reserved: bool = False


async def _back_off(run: SurvivalRun, s: Snapshot, near: list, radius: float) -> None:
    """Retreat from the nearest threat until it is two blocks beyond the abort radius (dead
    reckoning on F3 while it is behind the player), then face it again to re-check."""
    t = nearest(near)
    point = estimate_position(run.mc, s, t) if t is not None else None
    if point is None:
        b = bearing_of(s, t) if t is not None else None
        if b is None:
            return
        s, moved = await retreat(run.mc, wrap_degrees(b + 180.0), run.cfg.eat_retreat_ticks)
    else:
        s, moved = await retreat_from(run.mc, [point], radius + 2.0, run.cfg.eat_retreat_ticks)
        await look_back(run.mc, point, pitch=0.0)
    run.note(f"retreated {moved:.1f} blocks from {t.cls if t else 'a threat'}")


async def eat_to(run: SurvivalRun, target: int, *, food: str | None = None, before_fight: bool = False, allow_reserved: bool = False) -> tuple[int, int, list[str]]:
    """Eat until the HUD hunger reaches ``target``. Returns (start hunger, end hunger, foods eaten).

    The hostile check runs before every item on a capture with the detection channel known;
    an unknown channel stops the eating (fail closed)."""
    s = await run.snap(HUD, DETECTIONS)
    hunger = s.hunger
    if hunger is None:
        raise SkillFailure("survival.perception_unknown", "hunger unknown (HUD)")
    start = hunger
    eaten: list[str] = []
    radius = run.cfg.eat_abort_hostile_blocks
    top = run.facts.max_hunger
    for _ in range(16):
        if hunger >= target and not (allow_reserved and not eaten):
            break
        near = threats_within(s, radius)
        if near is None:
            raise SkillFailure("survival.perception_unknown", "detections unknown: no eating without the hostile check", partial=bool(eaten))
        if near:
            await _back_off(run, s, near, radius)
            s = await run.snap(HUD, DETECTIONS)
            still = threats_within(s, radius)
            if still is None:
                raise SkillFailure("survival.perception_unknown", "detections unknown after backing off", partial=bool(eaten))
            if still:
                raise SkillFailure("survival.hostile_near", f"{near[0].cls} within {radius:g} blocks", partial=bool(eaten))
        step_target = max(hunger + 1, 1) if hunger < target else target
        r = await run.m.items.eat(food=food, until_hunger=min(step_target, top), before_fight=before_fight, allow_reserved=allow_reserved and not eaten)
        run.keep(r)
        if not r.ok:
            if r.reason in ("motor.no_food", "motor.item_missing") and eaten:
                raise SkillFailure("survival.food_exhausted", f"hunger {hunger}/{target} after {len(eaten)} items", partial=True)
            raise SkillFailure.from_motor(r, partial=bool(eaten))
        eaten.extend(r.data.get("eaten") or [])
        after = r.data.get("hunger_after")
        hunger = int(after) if isinstance(after, int) else hunger + 1
        s = await run.snap(HUD, DETECTIONS)
        if s.hunger is not None:
            hunger = s.hunger
    return start, hunger, eaten


async def _eat(run: SurvivalRun, p: EatParams) -> Outcome:
    s = await run.snap(HUD)
    if s.hunger is None:
        raise SkillFailure("survival.perception_unknown", "hunger unknown (HUD)")
    goal = p.target_hunger if p.target_hunger is not None else max(run.risk.pre_fight_min_hunger, run.facts.regen_min_hunger)
    goal = min(goal, run.facts.max_hunger)
    if s.hunger >= goal and not p.allow_reserved:
        run.add_evidence([s.hud_evidence(f"hunger {s.hunger} already at or above {goal}", after=s.hunger)])
        run.data.update({"hunger_before": s.hunger, "hunger_after": s.hunger, "eaten": []})
        # a no-op is not a success: an arbiter that reads SUCCEEDED as progress picked it forever
        # (runner.md cross-module bug 5; live S1 with Claude picking, 2026-10-06)
        raise SkillFailure("survival.not_needed", f"hunger {s.hunger} >= {goal}: nothing to eat")
    if p.food is None:
        # nothing to eat is known before the hostile check (which fails closed on an unknown detection
        # channel): the outcome then says why, and nobody retries it as a perception problem (C2 and D1,
        # 2026-10-07: 9 and 5 "perception_unknown" eats on a fresh spawn with no food at all)
        from rsg.knowledge.foods import FoodTable, food_held

        held = food_held(s.hotbar, run.view.inventory, FoodTable.from_facts(run.ctx.facts), s.hunger, allow_reserved=p.allow_reserved)
        if held is False:
            run.data.update({"hunger_before": s.hunger, "hunger_after": s.hunger, "eaten": []})
            raise SkillFailure("survival.no_food", f"hunger {s.hunger}: no food in the hotbar or the inventory")
    start, end, eaten = await eat_to(run, goal, food=p.food, before_fight=p.before_fight, allow_reserved=p.allow_reserved)
    run.data.update({"hunger_before": start, "hunger_after": end, "eaten": eaten, "target": goal})
    if end < goal:
        raise SkillFailure("survival.food_exhausted", f"hunger {end} short of {goal}", partial=bool(eaten))
    return run.succeeded(f"ate {len(eaten)}: hunger {start} -> {end}")


EAT = SurvivalSkill(
    make_spec(NAME, "Eat the best safe food to the pre-fight hunger (INV-E); retreat first if a hostile is within 3 blocks", EatParams, 600, 2400, risk=RiskClass.SAFE),
    _eat,
)
