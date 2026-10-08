"""The offline end-to-end campaign: the full upper stack from spawn to the dragon's death on
ten SimBody seeds, in both strategist arms (knowledge ablation ``none`` and the scripted LLM
provider), with the progression set pieces driven by SimBody phase drivers.

Asserted per attempt: completion (credits seen and credited), phase progression through all
nine phases in order with IGT increasing, the evidence-backed milestones; across the campaign:
deadlines and their fallbacks firing (the structure box on every seed, Stables, a buried or
gapped End arrival, dragon deaths answered by re-entry), drilled and natural deaths recovered,
directives accepted only in the strategist arm. ``rsg sim-campaign`` renders the same report.
"""

import os

import pytest
from typer.testing import CliRunner

import rsg.cli as cli
from rsg.core.knowledge import PhaseId
from rsg.runner.sim_campaign import CampaignConfig, render_report, run_campaign

PHASES = [p.value for p in PhaseId]

# flaky only when other test processes load the machine (DEBT 10:35 [suite], 2026-10-08 [cleanup] HT-03): the gate runs it alone
pytestmark = pytest.mark.run_alone


@pytest.fixture(scope="module")
def campaign(tmp_path_factory):
    import asyncio

    out = tmp_path_factory.mktemp("campaign")
    cfg = CampaignConfig(seeds=tuple(range(1, 11)), arms=("none", "scripted_llm"), wall_timeout_s=900)
    workers = max(2, min(10, os.cpu_count() or 2))
    return asyncio.run(run_campaign(cfg, out_dir=out, workers=workers)), out


@pytest.mark.slow
def test_every_attempt_reaches_the_credits(campaign):
    report, out = campaign
    assert [a.arm for a in report.arms] == ["none", "scripted_llm"]
    for arm in report.arms:
        assert arm.attempts == 10
        assert arm.completed == 10, [(a.seed, a.outcome, a.detail) for a in report.attempts if a.arm == arm.arm and a.outcome != "completed"]
        assert arm.completion_rate == 1.0
        assert arm.igt_minutes_median is not None and 20.0 < arm.igt_minutes_median < 90.0
    assert (out / "report.json").exists() and (out / "REPORT.md").exists()


@pytest.mark.slow
def test_phases_progress_in_order_with_credited_milestones(campaign):
    report, _ = campaign
    for a in report.attempts:
        entered = [p for p, _t in a.phases]
        assert entered == PHASES[1:], (a.arm, a.seed, entered)
        igt = [t for _p, t in a.phases]
        assert igt == sorted(igt) and igt[-1] < a.igt_seconds
        for m in ("ow.kit_complete", "portal.lit", "portal.entered_nether", "nether.gold_boots_on", "pearls.pearls_14", "fortress.rods_7", "exit.eye_sank", "stronghold.portal_room", "end.inside_ring", "dragon.crystals_cleared", "dragon.exit_portal_entered"):
            assert m in a.milestones, (a.arm, a.seed, m)
        assert a.furthest_phase == "dragon"


@pytest.mark.slow
def test_deadlines_and_fallbacks_fire(campaign):
    report, _ = campaign
    for a in report.attempts:
        # no Overworld structure is ever recorded: the 2-minute structure box fires on every seed
        assert "ow.structure_box" in a.deadlines and "ow.go_structureless" in a.fallbacks
    for arm in report.arms:
        assert arm.deadlines_fired.get("pearls.stables", 0) >= 1 and arm.fallbacks_fired.get("pearls.leave_bastion", 0) >= 1
        end = arm.deadlines_fired.get("end.buried", 0) + arm.deadlines_fired.get("end.gap", 0)
        assert end >= 1
        assert arm.fallbacks_fired.get("end.staircase_west", 0) + arm.fallbacks_fired.get("end.sneak_bridge_west", 0) >= 1
        # an End death is answered by the dragon.death deadline and the re-entry fallback
        assert arm.deadlines_fired.get("dragon.death", 0) == arm.fallbacks_fired.get("dragon.respawn_reenter", 0)


@pytest.mark.slow
def test_deaths_are_recovered(campaign):
    report, _ = campaign
    drilled = [a for a in report.attempts if a.seed % 3 == 0]
    for a in drilled:
        fortress = [d for d in a.deaths if d[0] == "fortress"]
        assert fortress and all(rec for _p, _c, rec in fortress), (a.arm, a.seed, a.deaths)
        assert a.recovered_deaths >= 1
        assert a.outcome == "completed"
    for arm in report.arms:
        assert sum(arm.deaths_by_phase.values()) >= len(drilled) // 2
        assert arm.deaths_recovered >= 3


@pytest.mark.slow
def test_strategist_arms(campaign):
    report, _ = campaign
    by = {a.arm: a for a in report.arms}
    assert by["none"].directives_accepted == 0
    assert all(a.strategist_calls == 0 for a in report.attempts if a.arm == "none")
    assert by["scripted_llm"].directives_accepted > 0
    assert all(a.strategist_calls > 0 for a in report.attempts if a.arm == "scripted_llm")
    sub = report.attempts[0].substituted_skills
    assert "survival.eat" not in sub and "survival.sleep_or_seal_in" not in sub  # survival skills stay real
    assert set(report.attempts[0].spec_overrides) == {"nether.fortress_approach", "nether.spawner_bunker", "nether.arrival", "endgame.end_arrival"}
    text = render_report(report)
    assert "| none | 10/10 | 100% |" in text and "| scripted_llm | 10/10 | 100% |" in text


@pytest.mark.slow
def test_cli_sim_campaign_reports(tmp_path):
    res = CliRunner().invoke(cli.app, ["sim-campaign", "--seeds", "1", "--start-seed", "4", "--arms", "none", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "# SimBody campaign" in res.output
    assert "| none | 1/1 | 100% |" in res.output
    assert "deaths (by phase)" in res.output and (tmp_path / "REPORT.md").exists()


@pytest.mark.slow
def test_think_pauses_never_land_on_a_running_skill(tmp_path):
    """Pause-tier strategist calls inside think pauses (as ``rsg run --tier pause`` wires them):
    across whole attempts no think pause starts while a skill holds the body lease."""
    import asyncio
    import json

    cfg = CampaignConfig(seeds=(4, 5), arms=("scripted_llm",), wall_timeout_s=600, max_steps=1500, think_in_pause_tier=True)
    report = asyncio.run(run_campaign(cfg, out_dir=tmp_path, workers=2))
    assert all(a.outcome != "crashed" for a in report.attempts), [(a.seed, a.detail) for a in report.attempts]
    total = 0
    for a in report.attempts:
        owner, leased, thinks = None, 0, 0
        for line in (tmp_path / f"simcampaign-scripted_llm-drivers-{a.seed}" / "events.jsonl").read_text().splitlines():
            e = json.loads(line)
            if e["kind"] == "body_lock_changed":
                owner = e.get("owner")
            elif e["kind"] == "pause_started" and e.get("reason") == "think_strategist":
                thinks += 1
                leased += owner is not None
        assert thinks > 0 and leased == 0, (a.seed, thinks, leased)
        total += thinks
        assert a.directives_accepted > 0
    assert total >= 20


def test_one_crashing_attempt_does_not_lose_the_campaign(monkeypatch):
    import asyncio

    import rsg.runner.sim_campaign as sc

    async def boom(seed, arm, config, **kw):
        raise RuntimeError(f"skill bug on seed {seed}")

    monkeypatch.setattr(sc, "_run_sim_attempt", boom)
    report = asyncio.run(run_campaign(CampaignConfig(seeds=(1, 2), arms=("none",)), workers=1))
    assert [a.outcome for a in report.attempts] == ["crashed", "crashed"]
    assert "skill bug on seed 2" in report.attempts[1].detail
    assert report.arms[0].outcomes == {"crashed": 2}
