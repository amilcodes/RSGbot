"""Acceptance test 2: a SimBody end-to-end smoke run through ``run_agent`` (the ``rsg run``
back end): manifest before the first tick, the real registered skills, the WorldModel fed by
every capture, the event log, the attempt record."""

import json

import pytest

from rsg.core.config import Settings
from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest
from rsg.runner.wiring import EXIT_ENDED, RunOptions, exit_code_for, run_agent


@pytest.fixture
def settings(tmp_path):
    return Settings.load(
        env={
            "RSG__PATHS__RUNS_DIR": str(tmp_path / "runs"),
            "RSG__PATHS__LESSONS_DIR": str(tmp_path / "lessons"),
            "RSG__MODELS__STRATEGIST_PROVIDER": "none",
        }
    )


@pytest.fixture
def craft_only_kit(monkeypatch):
    """This is a wiring smoke (25 quick decisions). ``overworld.craft_kit`` gathers by default
    since 2026-10-06, and SimBody's fresh spawn has no log in reach, so a gathering kit call runs
    minutes of IGT until the supervisor's stall fallbacks end the run; the smoke runs craft-only."""
    from rsg.skills.overworld.kit import CraftKitParams

    monkeypatch.setattr(CraftKitParams.model_fields["gather"], "default", False)
    CraftKitParams.model_rebuild(force=True)
    yield
    monkeypatch.undo()
    CraftKitParams.model_rebuild(force=True)


async def test_offline_simbody_smoke_run(settings, tmp_path, craft_only_kit):
    res = await run_agent(
        RunOptions(mode="offline", body="sim", scenario="fresh_spawn:3", max_steps=25, run_id="smoke-1", install_guards=False, evaluator=False),
        settings,
    )
    assert res.outcome is AttemptOutcome.ABORTED_OPERATOR and "stopped after 25 steps" in res.detail
    assert exit_code_for(res) == EXIT_ENDED
    run = tmp_path / "runs" / "smoke-1"
    man = RunManifest.model_validate_json((run / "manifest.json").read_text())
    assert man.body_kind == "sim" and man.ruleset["mode"] == "offline_sim" and man.ruleset_hash
    att = AttemptRecord.model_validate_json((run / "attempt.json").read_text())
    assert att.terminal_phase == "overworld_kit" and att.timing.igt_source == "agent_exact" and att.timing.igt_seconds > 0
    assert any(nc.startswith("strategist") for nc in att.not_configured)  # provider none: no strategist, said so
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    kinds = [e["kind"] for e in events]
    assert kinds[0] in ("run_started", "sim.scenario_loaded") and kinds[-1] == "run_ended"
    assert kinds.count("option_set_offered") >= 25 and kinds.count("skill_finished") >= 1
    assert "sim.truth" not in kinds  # ground truth never reaches the agent's log
    stack = res.stack
    assert stack is not None and stack.pump.captures > 25
    assert stack.world_model.latest().position.known  # the WorldModel saw SimBody's F3
    assert stack.executive.steps == 25
    assert stack.integration.ok
    assert "sprint" in man.notes and "evaluator: none" in man.notes  # integration gaps recorded before the first tick


async def test_realtime_run_reports_an_unconfigured_track_b_policy(tmp_path):
    from rsg.core.ruleset import TimingTier

    settings = Settings.load(
        env={
            "RSG__PATHS__RUNS_DIR": str(tmp_path / "runs"),
            "RSG__PATHS__LESSONS_DIR": str(tmp_path / "lessons"),
            "RSG__MODELS__STRATEGIST_PROVIDER": "none",
            "RSG__MODELS__POLICY_WEIGHTS_PATH": str(tmp_path / "policy.pt"),  # configured, but no file
        }
    )
    res = await run_agent(
        RunOptions(tier=TimingTier.REALTIME, mode="offline", body="sim", scenario="fresh_spawn:3", max_steps=3, run_id="rt-1", install_guards=False, evaluator=False),
        settings,
    )
    pol = [nc for nc in res.attempt.not_configured if nc.startswith("motor.policy")]
    assert pol and "policy.pt" in pol[0]
    assert res.stack is not None and "motor.policy_run" not in res.stack.registry.names()
