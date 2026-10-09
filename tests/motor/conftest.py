"""Fixtures for the motor tests: a SimHarness-backed MotorContext factory.

Tests may import the simulator (rsg.bodies.sim); the motor package itself may not.
"""

from dataclasses import dataclass
from typing import Any

import pytest

from rsg.bodies.sim import SimHarness, SimWorld
from rsg.core.bodylock import Lease, Priority
from rsg.core.outcome import Issuer, SkillCall
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillContext
from rsg.knowledge.facts import load_fact_base
from rsg.motor import Motor, MotorConfig, MotorContext


@dataclass
class MotorRig:
    h: SimHarness
    ctx: SkillContext
    lease: Lease
    m: Motor

    @property
    def mc(self) -> MotorContext:
        return self.m.mc

    @property
    def world(self) -> SimWorld:
        return self.h.world

    @property
    def player(self) -> Any:
        return self.h.world.player


@pytest.fixture(scope="session")
def full_facts():
    """Core facts + the knowledge module's data/facts (foods, recipes, tags)."""
    return load_fact_base()


@pytest.fixture
def rig(full_facts):
    async def make(world: SimWorld, *, tier: TimingTier = TimingTier.PAUSE, knowledge: bool = True, config: MotorConfig | None = None, inventory_mode: str = "truth", think_pause: str = "menu", **extras: Any) -> MotorRig:
        h = await SimHarness.create(world, tier=tier, inventory_mode=inventory_mode, think_pause=think_pause)
        if knowledge:
            h.facts = full_facts
        call = SkillCall(skill="test.motor", tick_budget=200_000, issued_by=Issuer.TEST, stage_epoch=0)
        ctx, lease = await h.context(call, Priority.SKILL, **extras)
        return MotorRig(h, ctx, lease, Motor(ctx, config=config))

    return make
