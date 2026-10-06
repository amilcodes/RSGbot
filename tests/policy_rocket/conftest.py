"""Fixtures for the pointing-controller tests: a SimHarness with the full fact base."""

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness, SimWorld
from rsg.core.ruleset import TimingTier
from rsg.knowledge.facts import load_fact_base


@pytest.fixture(scope="session")
def full_facts():
    return load_fact_base()


@pytest.fixture
def harness(full_facts):
    async def make(world: SimWorld, *, tier: TimingTier = TimingTier.REALTIME, **extras: Any) -> SimHarness:
        h = await SimHarness.create(world, tier=tier)
        h.facts = full_facts
        h.extras.update(extras)
        return h

    return make
