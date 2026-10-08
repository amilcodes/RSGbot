"""Preconditions of the Nether set pieces end as a clean FAILED outcome the model can read, never as an
exception out of the skill (DECISIONS 2026-10-07 [cleanup] A1-6)."""

from __future__ import annotations

import pytest

from rsg.bodies.sim import build_scenario
from rsg.core.outcome import OutcomeStatus, reason_registered
from rsg.skills.nether import ENDERMAN_CELL_HUNT
from rsg.skills.nether.config import NetherConfig

pytestmark = pytest.mark.slow


async def test_enderman_hunt_without_an_axe_fails_with_a_registered_reason(make_harness, run_skill):
    """MS-01: the hunt raised ``SkillFailure("survival.no_tool", ...)`` when no axe was carried, and
    ``survival.no_tool`` is not a registered code, so the constructor raised ValueError and the executor
    reported ``core.exception`` instead of a precondition the model can act on. It now ends FAILED
    ``survival.no_weapon`` (the fight skill's code for the same case)."""
    w = build_scenario("warped_forest_hunt", 1)
    inv = w.player.inventory
    for axe in NetherConfig().axes:
        inv.remove(axe, 64, any_variant=True)
    assert all(inv.count(axe, any_variant=True) == 0 for axe in NetherConfig().axes)
    h = await make_harness(w)
    out = await run_skill(h, ENDERMAN_CELL_HUNT)
    assert out.status is OutcomeStatus.FAILED, (out.status, out.reason, out.detail)
    assert out.reason == "survival.no_weapon" and reason_registered(out.reason), out.reason
    assert "no axe" in out.detail
    assert h.truth.alive and not h.truth.deaths
