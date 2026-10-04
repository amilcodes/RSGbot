"""Fixtures for the survival skill tests: SimBody harnesses with the full fact base.

Tests may import the simulator (rsg.bodies.sim); the survival package itself may not.
``world_model`` helpers stand in for the WorldModel's coordinate-book records (death
points, portals, bed spawn, chests) that a scenario built before the body started could not
have produced, with the same attrs the WorldModel writes.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness, SimWorld, build_scenario
from rsg.core.knowledge import FactBase
from rsg.core.outcome import Outcome
from rsg.core.ruleset import TimingTier
from rsg.knowledge.facts import load_fact_base
from rsg.skills.survival import SurvivalSkill


@pytest.fixture(scope="session")
def full_facts() -> FactBase:
    """Core facts + the knowledge module's data/facts (foods, player maxima, recipes, tags)."""
    return load_fact_base()


@pytest.fixture
def make_harness(full_facts):
    async def make(scenario: str | SimWorld, seed: int = 0, *, tier: TimingTier = TimingTier.PAUSE, inventory_mode: str = "truth", **params: Any) -> SimHarness:
        world = scenario if isinstance(scenario, SimWorld) else build_scenario(scenario, seed, **params)
        h = await SimHarness.create(world, tier=tier, inventory_mode=inventory_mode)
        h.facts = full_facts
        return h

    return make


@pytest.fixture
def run_skill():
    """``await run_skill(h, skill, params, budget=..., **extras)`` through run_skill_call (the one executor)."""

    async def run(h: SimHarness, skill: SurvivalSkill, params: dict[str, Any] | None = None, *, budget: int | None = None, **extras: Any) -> Outcome:
        await h.views.refresh()
        return await h.run_skill(skill, params or {}, tick_budget=budget or skill.spec.max_tick_budget, **extras)

    return run
