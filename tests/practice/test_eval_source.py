"""The eval module's OracleSource over the practice client."""


import pytest

from rsg.core.availability import Availability
from rsg.core.errors import CapabilityError, NotConfigured
from rsg.core.ruleset import Channel, install_ruleset
from rsg.core.units import Dimension
from rsg.eval.errors import OracleFeatureUnavailable
from rsg.eval.scenarios import ScenarioCollector, score_scenarios
from rsg.eval.sources import BastionType, OracleFeature, OracleOrigin, OracleSource, ScenarioOutcome, StructureQuery
from rsg.practice.eval_source import PracticeClientOracleSource, practice_oracle_source
from rsg.practice.scenarios import PracticeScenarios
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets


@pytest.fixture
def rs():
    r = practice_rulesets()["validation"]
    install_ruleset(r)
    return r


async def test_truth_from_the_live_session(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs))
        src = practice_oracle_source(c, rs.require(Channel.MINEFLAYER_STATE_FULL))
        assert isinstance(src, OracleSource) and src.origin is OracleOrigin.PRACTICE_MOD
        assert OracleFeature.SCENARIO in src.features()
        assert src.availability().availability is Availability.UNTESTED  # configured, not connected yet
        w = await src.world()
        assert w.seed is None and w.difficulty == "easy" and w.allow_commands is True and w.game_rule_bool("keepInventory") is False
        p = await src.player()
        assert p is not None and p.dimension is Dimension.OVERWORLD and p.count("golden_boots") == 1 and p.spawn == (10.0, 64.0, -2.0)
        bastions = await src.structures(StructureQuery(kinds=("bastion_remnant",), dimension=Dimension.NETHER, center=(0.0, 64.0, 0.0), radius_blocks=400))
        assert [b.bastion_type for b in bastions] == [BastionType.BRIDGE]
        assert srv.requests[-1][1] == "state.structures" and srv.requests[-1][2]["radius_chunks"] == 26
        with pytest.raises(OracleFeatureUnavailable):
            await src.structure_coverage(Dimension.NETHER, (0.0, 64.0, 0.0), 400)  # held data only: absence is not truth
        eye = await src.eye_target((100.5, 70.0, 20.5))
        assert eye.target == (1416.0, 0.0, -840.0) and eye.chunk_offset == (8, 8) and eye.found is True
        d = await src.dragon()
        assert d.end_loaded is False and d.alive is None
        with pytest.raises(OracleFeatureUnavailable):
            await src.advancements()
        assert src.availability().availability is Availability.AVAILABLE
        src.close()
        await c.close()


async def test_locate_mode_is_exhaustive_and_seed_needs_its_token(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.SEED))
        src = PracticeClientOracleSource(c, rs.require(Channel.MINEFLAYER_STATE_FULL), rs.require(Channel.SEED), locate=True)
        assert (await src.world()).seed == 123456789
        cov = await src.structure_coverage(Dimension.NETHER, (0.0, 64.0, 0.0), 400)
        assert cov.complete
        await src.structures(StructureQuery(kinds=("fortress",), dimension=Dimension.NETHER))
        assert srv.requests[-1][1] == "structures.locate"
        await c.close()


async def test_seed_token_given_to_the_source_reaches_the_client(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs))  # STATE_FULL only
        assert not c.holds(Channel.SEED)
        src = practice_oracle_source(c, rs.require(Channel.MINEFLAYER_STATE_FULL), rs.require(Channel.SEED))
        assert c.holds(Channel.SEED)
        assert (await src.world()).seed == 123456789
        src.close()
        await c.close()


def test_needs_state_full_token(rs):
    from rsg.practice.client import PracticeOracleClient

    c = PracticeOracleClient(*client_tokens(rs))
    with pytest.raises(CapabilityError):
        PracticeClientOracleSource(c, rs.require(Channel.COMMANDS))


async def test_scenario_records_by_run_id_and_collector(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        src = PracticeClientOracleSource(c, rs.require(Channel.MINEFLAYER_STATE_FULL))
        await src.start()
        sc = PracticeScenarios(c)
        collector = ScenarioCollector(src, poll_s=0.01)
        records = []
        for outcome in ("success", "failure", "success"):
            rec = await sc.start("fortress.blaze_bunker", params={"trial": len(records)})
            assert (await src.scenario_record(rec["run_id"])).outcome is None
            srv.finish_scenario(outcome, duration_ticks=1200)
            done = await collector.wait_finished(rec["run_id"], timeout_s=2)
            assert done is not None and done.outcome is ScenarioOutcome(outcome)
            records.append(rec["run_id"])
        # earlier runs are still answerable although scenario.status reports only the last one
        firsts = [await src.scenario_record(r) for r in records]
        assert [r.outcome.value for r in firsts] == ["success", "failure", "success"]
        scores = score_scenarios(firsts, max_retries=0, min_trials=1, target=0.5)
        assert scores["fortress.blaze_bunker"].passes_after_retries == 2
        assert await src.scenario_record("sc-unknown") is None
        src.close()
        await c.close()


async def test_collector_returns_none_rather_than_inventing(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        src = PracticeClientOracleSource(c, rs.require(Channel.MINEFLAYER_STATE_FULL))
        await src.start()
        rec = await PracticeScenarios(c).start("end.dragon_perch")
        assert await ScenarioCollector(src, poll_s=0.01).wait_finished(rec["run_id"], timeout_s=0.1) is None
        await c.close()


async def test_unconfigured_client_fails_closed(rs):
    from rsg.practice.client import PracticeOracleClient
    from rsg.practice.config import PracticeClientConfig

    c = PracticeOracleClient(*client_tokens(rs), config=PracticeClientConfig(), env={})
    src = PracticeClientOracleSource(c, rs.require(Channel.MINEFLAYER_STATE_FULL))
    assert src.availability().availability is Availability.NOT_CONFIGURED
    with pytest.raises(NotConfigured):
        await src.world()
