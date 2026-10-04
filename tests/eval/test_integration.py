"""Integrations that need something external. Skipped unless the env var names a real target.

* ``RSG_TEST_WORLD_DIR``: a real 1.16.1 single-player save (checks the world-file field names).
* ``RSG_TEST_OBS_URL`` (+ ``RSG_OBS_PASSWORD`` if needed): a running OBS with obs-websocket 5.x.
* ``RSG_TEST_SPEEDRUNIGT_RECORDS``: a real SpeedRunIGT records directory (checks the record schema).
"""

import os

import pytest

from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.units import Dimension
from rsg.eval.evaluator import ObsVideoHook, SpeedRunIgtRecordReader
from rsg.eval.oracle import WorldFileOracle
from rsg.eval.sources import StructureQuery


@pytest.mark.untested_integration
@pytest.mark.skipif(not os.environ.get("RSG_TEST_WORLD_DIR"), reason="set RSG_TEST_WORLD_DIR to a real 1.16.1 save")
async def test_real_world_save():
    rs = Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR)
    o = WorldFileOracle(os.environ["RSG_TEST_WORLD_DIR"], rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED))
    w = await o.world()
    assert w.seed is not None and w.version_name == "1.16.1"
    # WorldGenSettings field names (a default-generation save must read as default, never as unknown)
    from rsg.eval.verify_run import DEFAULT_WORLDGEN

    assert {k: getattr(w, k) for k in DEFAULT_WORLDGEN} == DEFAULT_WORLDGEN
    await o.stats()
    await o.advancements()
    await o.structures(StructureQuery(kinds=("bastion_remnant", "fortress"), dimension=Dimension.NETHER))
    # Level.Status names: a saved world has chunks at structure_starts or later
    from rsg.eval.oracle import status_has_structure_starts

    assert any(status_has_structure_starts(st) for st in o.chunk_statuses(Dimension.OVERWORLD).values())


@pytest.mark.untested_integration
@pytest.mark.skipif(not os.environ.get("RSG_TEST_OBS_URL"), reason="set RSG_TEST_OBS_URL to an obs-websocket 5.x address")
async def test_real_obs_start_stop():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, role=ProcessRole.EVALUATOR)
    hook = ObsVideoHook(os.environ["RSG_TEST_OBS_URL"], rs.require(Channel.VIDEO_RECORD))
    await hook.start()
    info = await hook.stop()
    assert info.output_path


@pytest.mark.untested_integration
@pytest.mark.skipif(not os.environ.get("RSG_TEST_SPEEDRUNIGT_RECORDS"), reason="set RSG_TEST_SPEEDRUNIGT_RECORDS to a SpeedRunIGT records directory")
def test_real_speedrunigt_record():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, role=ProcessRole.EVALUATOR)
    rec = SpeedRunIgtRecordReader(os.environ["RSG_TEST_SPEEDRUNIGT_RECORDS"], rs.require(Channel.SPEEDRUN_IGT_RECORD)).latest()
    assert rec is not None and rec.final_igt_ms is not None
