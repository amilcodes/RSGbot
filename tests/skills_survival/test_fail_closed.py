"""Never fabricate: unknown perception fails closed; SIM evidence is never credited in a ruleset run;
an outcome claiming a shelter means the shelter exists; the realtime tier works without pauses."""

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import RunMode, TimingTier
from rsg.skills.survival import BANK_OBJECTIVES, EAT, SEAL_IN, SET_RESPAWN, SURVIVAL_SKILLS
from rsg.skills.survival.events import ShelterBuilt


def events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


async def test_f3_hidden_fails_closed_everywhere(make_harness, run_skill):
    """With the debug overlay off nothing is placed, nothing is claimed."""
    w = tk.flat_world(seed=1, day_time=6000)
    tk.give(w, ("minecraft:cobblestone", 64), ("minecraft:white_bed", 1), ("minecraft:chest", 1), ("minecraft:ender_pearl", 3))
    w.client.f3 = False
    h = await make_harness(w)
    for skill in (SEAL_IN, SET_RESPAWN):
        out = await run_skill(h, skill)
        assert out.status in (OutcomeStatus.FAILED, OutcomeStatus.UNAVAILABLE, OutcomeStatus.PARTIAL), (skill.spec.name, out)
        assert out.status is not OutcomeStatus.SUCCEEDED
    assert not events(h, ShelterBuilt) and h.truth.respawn_point is None
    assert not w.events("block_placed")


async def test_hud_unknown_means_no_eating(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:bread", 4))
    w.player.hunger = 10
    h = await make_harness(w)
    w.config = w.config.model_copy(update={"perception_dropout": {"hud": 1.0}})
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.FAILED and out.reason in ("survival.perception_unknown", "motor.hud_unreadable")
    assert w.player.inventory.count("minecraft:bread") == 4


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_a_claimed_shelter_exists_under_perception_dropout(make_harness, run_skill, seed):
    w = tk.flat_world(seed=seed)
    tk.give(w, ("minecraft:cobblestone", 64))
    w.config = w.config.model_copy(update={"perception_dropout": {"f3": 0.2, "hud": 0.2}})
    h = await make_harness(w)
    out = await run_skill(h, SEAL_IN)
    if out.status is OutcomeStatus.SUCCEEDED:
        assert h.truth.enclosed()
    else:
        assert not events(h, ShelterBuilt)


async def test_sim_evidence_is_never_credited_in_a_ruleset_run(make_harness, run_skill):
    w = tk.flat_world(seed=2)
    tk.give(w, ("minecraft:cobblestone", 64))
    h = await make_harness(w)
    out = await run_skill(h, SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED
    assert out.credited_in(RunMode.OFFLINE_SIM)
    assert not out.credited_in(RunMode.RULESET_PAUSE) and not out.credited_in(RunMode.RULESET_REALTIME)


async def test_realtime_tier_runs_without_pausing(make_harness, run_skill):
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:cobblestone", 64))
    h = await make_harness(w, tier=TimingTier.REALTIME)
    out = await run_skill(h, SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED and h.truth.enclosed()
    assert h.clock.pause_count == 0


async def test_unverified_inventory_is_read_not_assumed(make_harness, run_skill):
    """Banking reads the inventory screen first (the ledger starts unknown in 'observed' mode)."""
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:cobblestone", 8))
    h = await make_harness(w, inventory_mode="observed")
    assert not h.views.latest().inventory.known
    out = await run_skill(h, BANK_OBJECTIVES)
    assert out.status is OutcomeStatus.SUCCEEDED and "nothing to bank" in out.detail
    assert h.views.latest().inventory.known


def test_every_skill_declares_safe_idle_and_budgets():
    for s in SURVIVAL_SKILLS:
        assert callable(getattr(s, "safe_idle"))
        assert 0 < s.spec.default_tick_budget <= s.spec.max_tick_budget
