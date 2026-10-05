"""Fixtures for the endgame skill tests: SimBody harnesses with the full fact base.

Tests may import the simulator (rsg.bodies.sim); the endgame package itself may not.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness, SimWorld, build_scenario
from rsg.core.knowledge import FactBase
from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.knowledge.facts import load_fact_base


@pytest.fixture(scope="session")
def full_facts() -> FactBase:
    """Core facts + the knowledge module's data/facts (recipes, eyes, strongholds, the End)."""
    return load_fact_base()


@pytest.fixture
def make_harness(full_facts):
    async def make(scenario: str | SimWorld, seed: int = 0, *, tier: TimingTier = TimingTier.PAUSE, inventory_mode: str = "truth", facts: FactBase | None = None, **params: Any) -> SimHarness:
        world = scenario if isinstance(scenario, SimWorld) else build_scenario(scenario, seed, **params)
        h = await SimHarness.create(world, tier=tier, inventory_mode=inventory_mode)
        h.facts = facts if facts is not None else full_facts
        return h

    return make


@pytest.fixture
def run_skill():
    """``await run_skill(h, skill, params, budget=..., **extras)`` through run_skill_call (the one executor)."""

    async def run(h: SimHarness, skill: Any, params: dict[str, Any] | None = None, *, budget: int | None = None, **extras: Any) -> Outcome:
        await h.views.refresh()
        return await h.run_skill(skill, params or {}, tick_budget=budget or skill.spec.max_tick_budget, **extras)

    return run


@pytest.fixture
def attempts(run_skill):
    """``await attempts(h, skill, params, n=2)``: the supervisor re-issues a failed set-piece
    step once (the scenario target is 99% after retries). Returns every outcome."""

    async def go(h: SimHarness, skill: Any, params: dict[str, Any] | None = None, *, n: int = 2, budget: int | None = None) -> list[Outcome]:
        outs: list[Outcome] = []
        for _ in range(n):
            out = await run_skill(h, skill, params, budget=budget)
            outs.append(out)
            if out.status is OutcomeStatus.SUCCEEDED or not h.world.player.alive:
                break
        return outs

    return go
