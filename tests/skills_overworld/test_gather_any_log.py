"""Live 2026-10-07 (best FULL run): ``gather item=#logs`` in a birch forest compiled to
``overworld.gather item=minecraft:birch_log`` (a birch log was already held) and failed with
``no gather rule for minecraft:birch_log``: the goal graph's gather rules are keyed per item and only
``acquire.oak_log`` exists. The gather rule now covers every log kind through the logs tag."""

import pytest

from rsg.bodies.sim.testkit import flat_world, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.knowledge.goal_graph import GoalGraph
from rsg.skills.overworld import GATHER


@pytest.mark.parametrize("wood", ["oak", "birch", "spruce", "jungle", "acacia", "dark_oak"])
def test_every_overworld_log_has_a_gather_rule(wood):
    g = GoalGraph.default()
    rid, rule = g.gather_rule(f"minecraft:{wood}_log")
    assert rid == "acquire.oak_log" and rule.method == "chop" and rule.source == f"minecraft:{wood}_log"
    assert g.gather_rule("minecraft:cobblestone")[1].source == "minecraft:stone"  # primary rules unchanged
    assert g.gather_rule("minecraft:birch_planks") is None  # crafted, never gathered


async def test_gather_birch_logs_in_view(make_harness, run_skill):
    w = flat_world(seed=7)
    for y in range(70, 74):
        set_block(w, 4, y, 2, "minecraft:birch_log")
    h = await make_harness(w)
    out = await run_skill(h, GATHER, {"item": "minecraft:birch_log", "count": 2})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.inventory.count("minecraft:birch_log") >= 2


@pytest.mark.parametrize("item", ["minecraft:gold_ingot", "minecraft:golden_boots", "minecraft:nether_gold_ore", "minecraft:crimson_stem", "minecraft:bell"])
def test_only_overworld_logs_borrow_a_rule(item):
    """Review 2026-10-07: the smallest-tag search also lent gold_block's 'mine with an iron pickaxe' rule to
    every piglin_loved item and the Overworld-only oak rule to Nether stems."""
    assert GoalGraph.default().gather_rule(item) is None
