"""Set-piece / scenario scoring after retries, fed by an OracleSource."""

import pytest

from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode
from rsg.eval.scenarios import ScenarioCollector, scenario_report, score_scenarios
from rsg.eval.sources import OracleOrigin, PracticeOracleSource, ScenarioOutcome, ScenarioRecordTruth
from rsg.eval.testing import FakePracticeCaller, FixtureOracleSource


def rec(run_id: str, outcome, *, scenario: str = "fortress.blaze_bunker", trial=None, tick: int = 0, igt_ticks: int | None = 2400, deaths: int = 0) -> ScenarioRecordTruth:
    return ScenarioRecordTruth(
        origin=OracleOrigin.FIXTURE,
        run_id=run_id,
        scenario=scenario,
        params={} if trial is None else {"trial": trial},
        outcome=None if outcome is None else ScenarioOutcome(outcome),
        start_server_tick=tick,
        duration_igt_ticks=igt_ticks,
        deaths=deaths,
        fact_ids=("V03",),
    )


def test_after_retries_scoring():
    records = [
        rec("a1", "failure", trial=1, tick=1),
        rec("a2", "success", trial=1, tick=2),
        rec("b1", "success", trial=2, tick=1),
        rec("c1", "failure", trial=3, tick=1, deaths=1),
        rec("c2", "timeout", trial=3, tick=2),
        rec("c3", "success", trial=3, tick=3),  # third try: beyond max_retries=1
        rec("d1", "aborted", trial=4, tick=1),
        rec("e1", None, trial=5),  # still running
    ]
    s = score_scenarios(records, max_retries=1, min_trials=3)["fortress.blaze_bunker"]
    assert s.trials == 3 and s.aborted == 1 and s.attempts == 6
    assert s.first_try_passes == 1 and s.passes_after_retries == 2
    assert s.rate_after_retries == pytest.approx(2 / 3) and s.first_try_rate == pytest.approx(1 / 3)
    assert s.target == 0.99 and s.meets_target is False and s.deaths == 1 and s.timeouts == 1
    assert s.median_success_igt_s == 120.0 and s.fact_ids == ("V03",)
    s2 = score_scenarios(records, max_retries=2, min_trials=3)["fortress.blaze_bunker"]
    assert s2.passes_after_retries == 3 and s2.meets_target is True and s2.ci_lower_meets_target is False
    # by default B3 (99%) needs 100 trials: 3 of 3 is not evidence of 99%
    s3 = score_scenarios(records, max_retries=2)["fortress.blaze_bunker"]
    assert s3.min_trials == 100 and s3.meets_target is None and scenario_report({"x": s3}).all_meet_target is None
    with pytest.raises(ValueError):
        score_scenarios(records, max_retries=-1)
    with pytest.raises(ValueError):
        score_scenarios(records, min_trials=0)


def test_min_trials_meets_target_on_enough_trials():
    from rsg.eval.scenarios import default_min_trials

    assert default_min_trials(0.99) == 100 and default_min_trials(0.5) == 2 and default_min_trials(0.0) == 1
    recs = [rec(f"t{i}", "success", trial=i) for i in range(100)]
    s = score_scenarios(recs)["fortress.blaze_bunker"]
    assert s.trials == 100 and s.meets_target is True and s.ci_lower_meets_target is False  # Wilson lower bound ~0.963


def test_ungrouped_records_are_their_own_trials_and_report():
    scores = score_scenarios([rec("x", "success", scenario="end.dragon_perch"), rec("y", "failure", scenario="end.dragon_perch")], target=0.5)
    s = scores["end.dragon_perch"]
    assert s.trials == 2 and s.rate_after_retries == 0.5 and s.meets_target is True
    rep = scenario_report(scores, required=["end.dragon_perch", "pearls.barter_booth"])
    assert rep.missing == ("pearls.barter_booth",) and rep.all_meet_target is None
    assert scenario_report(scores).all_meet_target is True
    assert scenario_report({}).all_meet_target is None


async def test_collector_waits_for_a_finished_record():
    responses = iter([{"run_id": "sc-1", "scenario": "s", "outcome": None}, {"run_id": "sc-1", "scenario": "s", "outcome": "success", "stats": {"deaths": 0}}])
    fake = FakePracticeCaller({"scenario.status": lambda: next(responses)})
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    src = PracticeOracleSource(fake, rs.require(Channel.MINEFLAYER_STATE_FULL))
    got = await ScenarioCollector(src, poll_s=0.0).wait_finished("sc-1", timeout_s=5)
    assert got.outcome is ScenarioOutcome.SUCCESS and len(fake.calls) == 2


async def test_collector_times_out_without_fabricating():
    src = FixtureOracleSource(scenarios=[rec("sc-2", None)])
    assert await ScenarioCollector(src, poll_s=0.0).wait_finished("sc-2", timeout_s=0.0) is None
