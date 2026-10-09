"""The coded scheduler covering for a model (``CodedScheduler.decide_covering``, 2026-10-08 [early-fixes] FIX-3).

Pre-existing bug (flags off; sim eval of the early-game study, Direct v2 @ guarded): one coded pick in the model's
place ("invalid answer after repair"), with the directive's ``gather cobblestone 6`` objective on failure cool-down,
fell to the phase default ``overworld.craft_kit {items: null}``: the whole exit-gate kit (64 cobblestone) on a 12000-
tick budget. It ran ~500 s, mined 80-99 cobblestone and wore out the only pickaxe. A covering pick is now bounded to
the goal it covers for (plus a small margin), its budget capped; the plain coded arbiter is unchanged.
"""

from __future__ import annotations

from rsg.arbiter import CodedScheduler, CodedTier
from rsg.arbiter.base import CallBuilder
from rsg.arbiter.coded import covering_goal
from rsg.arbiter.testing import arbiter_view, directive, offer, option_set, registry
from rsg.core.directive import ObjectiveSpec
from rsg.core.ledger import InventoryItem, InventorySnapshot
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.knowledge.facts import load_fact_base
from rsg.skills.overworld.kit import CRAFT_KIT, GATHER

FACTS = load_fact_base()
COBBLE = "minecraft:cobblestone"
GOAL = directive(objectives=[ObjectiveSpec(kind="skill", target="overworld.gather", params={"item": COBBLE, "count": 6}, priority=10)])


def sched() -> CodedScheduler:
    return CodedScheduler(facts=FACTS, calls=CallBuilder(registry=registry(CRAFT_KIT.spec, GATHER.spec)))


def view(*items: tuple[str, int], tick: int = 2000):
    inv = InventorySnapshot(items=tuple(InventoryItem(item=i, count=n, verified_at=Stamp(tick=0, wall=0.0), provenance=Provenance.PIXEL_GUI) for i, n in items), known=True)
    return arbiter_view(igt_ticks=tick).evolve(inventory=inv)


def offers():
    return option_set(offer("overworld.gather", 1.0), offer("overworld.craft_kit", 1.5))


async def _gather_cooling(s: CodedScheduler, v) -> None:
    """The model's gather failed just now (the eval: core.timeout twice): it is on failure cool-down."""
    d = await s.choose(v, GOAL, offers())
    assert d.chosen == "overworld.gather"
    s.record_outcome(Outcome.failed(d.call, "core.timeout"), v)


async def test_the_eval_repro_old_pick_is_the_whole_exit_gate_kit():
    """What decide_sync (the plain coded arbiter, and the old fallback) picks here: kept for the coded arm."""
    s = sched()
    v = view(("minecraft:wooden_pickaxe", 1), (COBBLE, 2))
    await _gather_cooling(s, v)
    d = s.decide_sync(view(("minecraft:wooden_pickaxe", 1), (COBBLE, 2), tick=2001), GOAL, offers())
    assert d.call.skill == "overworld.craft_kit" and d.call.params["items"] is None and d.tier == CodedTier.PHASE_DEFAULT
    assert d.call.tick_budget == 12000


async def test_a_covering_kit_pick_is_bounded_to_the_covered_goal():
    s = sched()
    v = view(("minecraft:wooden_pickaxe", 1), (COBBLE, 2))
    await _gather_cooling(s, v)
    d = s.decide_covering(view(("minecraft:wooden_pickaxe", 1), (COBBLE, 2), tick=2001), GOAL, offers(), why="coded_once")
    assert d.call.skill == "overworld.craft_kit"
    assert d.call.params["items"] == {COBBLE: 8}  # held 2 + the 6 the model asked for; never the 64 of the exit-gate kit
    assert d.call.tick_budget == s.config.cover_max_tick_budget == 2400
    assert "covering for the model (coded_once)" in (d.rationale or "") and "not the whole exit-gate kit" in (d.rationale or "")


async def test_a_covering_gather_is_capped_at_the_goal_plus_margin():
    s = sched()
    big = option_set(offer("overworld.gather", 1.0, params={"item": COBBLE, "count": 64}))
    d = s.decide_covering(view((COBBLE, 1)), GOAL, big, why="coded_takeover")
    assert d.call.skill == "overworld.gather" and d.call.params["count"] == 6 + s.config.cover_margin  # 8 more: the 6 asked + the margin
    assert "count 64 -> 8" in (d.rationale or "")


async def test_a_gather_within_the_goal_keeps_its_count_and_only_the_budget_is_capped():
    s = sched()
    d = s.decide_covering(view(), GOAL, offers(), why="coded_once")
    assert d.call.skill == "overworld.gather" and d.call.params["count"] == 6
    assert d.call.tick_budget == min(GATHER.spec.default_tick_budget, 2400)


async def test_no_goal_bounds_the_kit_to_the_next_tool():
    s = sched()
    only_kit = option_set(offer("overworld.craft_kit", 1.5))
    d = s.decide_covering(view(("minecraft:wooden_pickaxe", 1)), None, only_kit, why="coded_rest:budget_exhausted")
    assert d.call.params["items"] == {"minecraft:stone_pickaxe": 1}
    d0 = s.decide_covering(view(), None, only_kit, why="coded_rest:budget_exhausted")
    assert d0.call.params["items"] == {"minecraft:wooden_pickaxe": 1}
    both = s.decide_covering(view(("minecraft:wooden_pickaxe", 1), ("minecraft:stone_pickaxe", 1)), None, only_kit, why="coded_rest:usage_limit")
    assert both.call.params["items"] is None and both.call.tick_budget == 2400  # past the ladder: the kit, budget capped


async def test_safety_picks_are_never_bounded():
    s = sched()
    on_fire = arbiter_view(on_fire=True)
    d = s.decide_covering(on_fire, GOAL, option_set(offer("overworld.gather", 1.0), offer("reflex.extinguish", 0.5)), why="coded_once")
    assert d.call.skill == "reflex.extinguish" and d.tier == CodedTier.SAFETY and "covering" not in (d.rationale or "")


def test_covering_goal_reads_gather_kit_and_item_target_objectives():
    d = directive(
        objectives=[
            ObjectiveSpec(kind="skill", target="overworld.gather", params={"item": COBBLE, "count": 3}),
            ObjectiveSpec(kind="skill", target="overworld.craft_kit", params={"items": {"minecraft:stone_pickaxe": 1}}),
            ObjectiveSpec(kind="item_target", target="minecraft:oak_log", params={"count": 4}),
            ObjectiveSpec(kind="milestone", target="ow.iron_pickaxe"),
        ]
    )
    assert covering_goal(d, view((COBBLE, 5))) == {COBBLE: 8, "minecraft:stone_pickaxe": 1, "minecraft:oak_log": 4}
    assert covering_goal(None, view()) == {}


async def test_a_long_skill_keeps_its_budget_when_covered():
    """Review 2026-10-08 [early-fixes]: the 2400-tick cap applied to every covering pick, so endgame.triangulate
    (default 24000 ticks; ~390 s IGT on the sim's stronghold_dig_site) ran in 120 s slices that timed out three times,
    the supervisor's same-call loop threshold. Only the gather and kit skills the FIX-3 bug involved are capped."""
    from rsg.skills.endgame import DIG_TO_STRONGHOLD, TRIANGULATE
    from rsg.skills.nether.barter import BOOTH_BARTER

    specs = (TRIANGULATE.spec, BOOTH_BARTER.spec, DIG_TO_STRONGHOLD.spec)
    s = CodedScheduler(facts=FACTS, calls=CallBuilder(registry=registry(*specs)))
    for spec in specs:
        opts = option_set(offer(spec.name, 1.0), phase=None)
        plain = s.decide_sync(arbiter_view(), None, opts)
        d = s.decide_covering(arbiter_view(), None, opts, why="coded_takeover")
        assert plain.call is not None and d.call is not None and d.call.skill == spec.name
        assert plain.call.tick_budget > s.config.cover_max_tick_budget
        assert d.call.tick_budget == plain.call.tick_budget, spec.name
