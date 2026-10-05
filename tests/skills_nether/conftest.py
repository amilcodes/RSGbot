"""Fixtures for the Nether skill tests: SimBody harnesses with the full fact base.

Tests may import the simulator (rsg.bodies.sim); the nether package itself may not. The
WorldModel's coordinate-book records a scenario built before the body started could not have
produced (the home portal pair, the respawn bed) are stood in with the survival module's
test helpers, which write the WorldModel's own attrs.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness, SimWorld, build_scenario
from rsg.core.knowledge import FactBase
from rsg.core.outcome import Outcome
from rsg.core.ruleset import TimingTier
from rsg.knowledge.facts import load_fact_base
from rsg.skills.nether import NetherSkill


@pytest.fixture(scope="session")
def full_facts() -> FactBase:
    """Core facts + the knowledge module's data/facts (recipes, foods, player maxima, tags)."""
    return load_fact_base()


@pytest.fixture
def make_harness(full_facts):
    async def make(scenario: str | SimWorld, seed: int = 0, *, tier: TimingTier = TimingTier.PAUSE, inventory_mode: str = "observed", **params: Any) -> SimHarness:
        world = scenario if isinstance(scenario, SimWorld) else build_scenario(scenario, seed, **params)
        h = await SimHarness.create(world, tier=tier, inventory_mode=inventory_mode)
        h.facts = full_facts
        return h

    return make


@pytest.fixture
def run_skill():
    """``await run_skill(h, skill, params, budget=..., **extras)`` through run_skill_call (the one executor)."""

    async def run(h: SimHarness, skill: NetherSkill, params: dict[str, Any] | None = None, *, budget: int | None = None, **extras: Any) -> Outcome:
        await h.views.refresh()
        return await h.run_skill(skill, params or {}, tick_budget=budget or skill.spec.max_tick_budget, **extras)

    return run
