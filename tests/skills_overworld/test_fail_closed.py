"""Fail closed: missing facts, wrong dimension, unreadable perception, missing items, unmet
preconditions. Nothing is assumed and no success is ever reported without evidence; SIM
evidence is never credited in a ruleset run."""

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import RunMode
from rsg.core.units import BlockPos, Dimension
from rsg.motor.geometry import Heading
from rsg.skills.overworld import BURIED_TREASURE, CRAFT_KIT, ENDERMAN_CELL_HUNT, KILL_GOLEM, SPAWN_SURVEY, STAIRCASE_DOWN
from rsg.skills.overworld.testing import record_structure
from rsg.skills.portal import CAST, FIND_LAVA, LIGHT, PREPARE_POOL
from rsg.skills.portal.frame import FramePlan, FrameSite


async def test_unconfigured_fact_base_is_unavailable(make_harness, run_skill):
    h = await make_harness(flat_world(seed=1), facts=FactBase([]))
    out = await run_skill(h, CRAFT_KIT)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.not_configured"


@pytest.mark.parametrize("skill", [FIND_LAVA, PREPARE_POOL, CAST, LIGHT])
async def test_portal_skills_refuse_the_nether(make_harness, run_skill, skill):
    h = await make_harness("nether_arrival", 1)
    out = await run_skill(h, skill)
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.wrong_dimension"


@pytest.mark.parametrize("skill", [SPAWN_SURVEY, STAIRCASE_DOWN, BURIED_TREASURE])
async def test_overworld_skills_refuse_the_nether(make_harness, run_skill, skill):
    h = await make_harness("nether_arrival", 1)
    out = await run_skill(h, skill)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.wrong_dimension"


async def test_hidden_f3_fails_closed(make_harness, run_skill):
    w = flat_world(seed=2)
    w.client.f3 = False
    h = await make_harness(w)
    out = await run_skill(h, FIND_LAVA)
    assert out.status is OutcomeStatus.FAILED and out.reason in ("portal.perception_unknown", "motor.f3_unreadable")


async def test_no_lava_in_view(make_harness, run_skill):
    h = await make_harness(flat_world(seed=3))
    out = await run_skill(h, FIND_LAVA, {"max_travel_blocks": 16.0})
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.no_lava"


async def test_prepare_without_a_bucket(make_harness, run_skill):
    h = await make_harness("lava_pool_portal_site", 1)
    inv = h.world.player.inventory
    for i, st in enumerate(inv.main):
        if st is not None and "bucket" in st.item:
            inv.main[i] = None
    out = await run_skill(h, PREPARE_POOL)
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.no_bucket"


async def test_cast_without_a_planned_frame(make_harness, run_skill):
    h = await make_harness("lava_pool_portal_site", 1)
    out = await run_skill(h, CAST)
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.site_unknown"


def _hand_built_frame(w, *, complete: bool) -> FramePlan:
    """An obsidian frame on a flat floor (bottom row sunk into it), as a cast would leave it."""
    plan = FramePlan(FrameSite(BlockPos(2, 69, 3), Heading.EAST, Heading.NORTH), reservoir=False)
    cells = list(plan.frame_cells().values())
    if not complete:
        cells = cells[:-1]
    for c in cells:
        set_block(w, c.x, c.y, c.z, "minecraft:obsidian")
    return plan


def _record_frame(h, plan: FramePlan) -> None:
    attrs = {"purpose": "portal_frame", **plan.describe()}
    record_structure(h.coords, h.writer, CoordKind.WAYPOINT, (plan.site.origin.x + 0.5, plan.site.origin.y + 1.0, plan.site.origin.z + 0.5), attrs=attrs)


async def test_light_needs_the_whole_frame(make_harness, run_skill):
    w = flat_world(seed=4)
    give(w, ("minecraft:flint_and_steel", 1))
    plan = _hand_built_frame(w, complete=False)
    h = await make_harness(w)
    _record_frame(h, plan)
    out = await run_skill(h, LIGHT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.frame_incomplete"


async def test_light_needs_a_lighter_and_lights_with_one(make_harness, run_skill):
    w = flat_world(seed=5)
    plan = _hand_built_frame(w, complete=True)
    h = await make_harness(w)
    _record_frame(h, plan)
    out = await run_skill(h, LIGHT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "portal.no_lighter"
    give(w, ("minecraft:flint_and_steel", 1))
    out = await run_skill(h, LIGHT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.lit_portals(Dimension.OVERWORLD)
    portals = h.coords.snapshot().query(CoordKind.OW_PORTAL, Dimension.OVERWORLD, include_proposed=True)
    assert portals and portals[0].attrs["lit"] is True
    # SIM evidence counts offline, never in a ruleset run
    assert out.credited_in(RunMode.OFFLINE_SIM) and not out.credited_in(RunMode.RULESET_PAUSE)


async def test_kill_golem_refuses_off_the_pillar(make_harness, run_skill):
    w = flat_world(seed=6)
    give(w, ("minecraft:stone_axe", 1))
    w.spawn_mob("iron_golem", Dimension.OVERWORLD, (2.5, 70.0, 0.5), persistent=True)
    h = await make_harness(w)
    out = await run_skill(h, KILL_GOLEM)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.not_on_pillar"
    assert h.world.entities_near(Dimension.OVERWORLD, (2.5, 70.0, 0.5), 3.0)[0].health == 100.0


async def test_enderman_hunt_only_at_night(make_harness, run_skill):
    w = flat_world(seed=7, day_time=6000)
    give(w, ("minecraft:stone_axe", 1), ("minecraft:cobblestone", 64))
    h = await make_harness(w)
    out = await run_skill(h, ENDERMAN_CELL_HUNT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.not_night"


async def test_buried_treasure_needs_a_map_or_a_record(make_harness, run_skill):
    h = await make_harness(flat_world(seed=8))
    out = await run_skill(h, BURIED_TREASURE)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.no_map"


async def test_staircase_needs_a_pickaxe(make_harness, run_skill):
    w = flat_world(seed=9)
    fill(w, -24, 40, -24, 24, 66, 24, "minecraft:stone")
    h = await make_harness(w)
    out = await run_skill(h, STAIRCASE_DOWN)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.no_tool"


async def test_survey_with_detections_unreadable(make_harness, run_skill):
    w = flat_world(seed=10)
    w.config.perception_dropout["detections"] = 1.0
    h = await make_harness(w)
    out = await run_skill(h, SPAWN_SURVEY)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.perception_unknown"


async def test_survey_with_most_of_the_horizon_unread_claims_no_absence(make_harness, run_skill):
    """More than the configured share of the look unreadable: what was seen is recorded, but the
    survey does not report 'nothing there' (no structureless route from an unread horizon)."""
    w = flat_world(seed=10)
    w.config.perception_dropout["detections"] = 0.85
    h = await make_harness(w)
    out = await run_skill(h, SPAWN_SURVEY, {"pillar": False})
    assert out.reason == "overworld.perception_unknown", (out.reason, out.detail)
    assert out.status is not OutcomeStatus.SUCCEEDED


async def test_treasure_map_unreadable_is_unknown_not_unseen(make_harness, run_skill):
    from rsg.bodies.sim.inventory import SimStack

    w = flat_world(seed=12)
    w.player.inventory.add(SimStack("minecraft:filled_map", 1, "buried_treasure", extra={"target": (25, 25)}))
    w.config.perception_dropout["detections"] = 1.0
    h = await make_harness(w)
    out = await run_skill(h, BURIED_TREASURE)
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.perception_unknown", (out.reason, out.detail)


async def test_survey_with_detections_unreadable_fails_fast(make_harness, run_skill):
    """A detection channel unreadable from the first captures (live S1 2026-10-07: no detector
    weights, classical CV capped below the confidence floor) fails the survey after
    ``survey_blind_abort_captures`` captures, not after the whole ~12 s look box."""
    w = flat_world(seed=10)
    w.config.perception_dropout["detections"] = 1.0
    h = await make_harness(w)
    out = await run_skill(h, SPAWN_SURVEY, {"pillar": False})
    assert out.status is OutcomeStatus.FAILED and out.reason == "overworld.perception_unknown"
    assert out.ticks_used is not None and out.ticks_used < 100, out.ticks_used
