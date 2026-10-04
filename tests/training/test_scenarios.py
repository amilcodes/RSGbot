"""Practice-scenario specs match the rsg-practice catalogue; scenario control over a session."""

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from rsg.core.errors import CapabilityError, NotConfigured
from rsg.core.knowledge import PhaseId, load_validation_facts
from rsg.core.ruleset import Channel
from rsg.core.units import seconds_to_ticks
from rsg.training.episodes import SegmentTag
from rsg.training.scenarios import (
    PRACTICE_SCENARIOS,
    SCENARIOS_BY_ID,
    PracticeScenarioControl,
    PracticeScenarioSpec,
    ScenarioControl,
    curriculum_weights,
    scenario,
    scenarios_for_skill,
)
from rsg.training.testing import FakeOracleSession, OracleError, training_ruleset
from rsg.training.training_mode import TrainingMode

DOC = Path(__file__).resolve().parents[2] / "docs" / "PRACTICE_MOD.md"
MOD_JSON = Path(__file__).resolve().parents[2] / "mods" / "rsg-practice" / "src" / "main" / "resources" / "rsg_practice" / "scenarios.json"


def _doc_ids() -> set[str]:
    text = DOC.read_text(encoding="utf-8")
    block = text.split("The scenario ids are:", 1)[1].split("\n\n", 2)[1]
    return set(re.findall(r"`([a-z_]+\.[a-z_]+)`", block))


def test_catalogue_matches_the_practice_mod():
    ids = [s.id for s in PRACTICE_SCENARIOS]
    assert len(ids) == len(set(ids)) == len(_doc_ids())
    assert set(ids) == _doc_ids()
    if MOD_JSON.exists():  # the mod's own resource is the source of truth when present
        mod_ids = {s["id"] for s in json.loads(MOD_JSON.read_text(encoding="utf-8"))["scenarios"]}
        assert set(ids) == mod_ids
    assert set(SCENARIOS_BY_ID) == set(ids)


def test_five_set_pieces_are_marked():
    set_pieces = {s.id for s in PRACTICE_SCENARIOS if s.set_piece}
    for required in ("portal.lava_pool_cast", "portal.cave_lava_cast", "pearls.barter_booth", "fortress.blaze_bunker", "exit.eye_triangulation", "end.dragon_perch"):
        assert required in set_pieces


def test_specs_reference_real_facts_phases_and_segments():
    vids = {v.id for v in load_validation_facts()}
    for s in PRACTICE_SCENARIOS:
        assert set(s.fact_ids) <= vids, s.id
        assert isinstance(s.phase, PhaseId) and s.segments
        assert s.episode_ticks == seconds_to_ticks(s.episode_seconds)
    segs = {t for s in PRACTICE_SCENARIOS for t in s.segments}
    for weighted in (SegmentTag.BASTION, SegmentTag.FORTRESS, SegmentTag.EYE_MEASUREMENT, SegmentTag.END):
        assert weighted in segs


def test_lookups_and_curriculum():
    assert scenario("end.arrival").sim_scenario == "end_arrival_gap"
    with pytest.raises(KeyError):
        scenario("nope")
    assert {s.id for s in scenarios_for_skill("nether.spawner_bunker")} == {"fortress.blaze_bunker", "fortress.blaze_bunker_fire_res"}
    w = curriculum_weights()
    assert sum(w.values()) == pytest.approx(1.0) and w["pearls.barter_booth"] > w["spawn.ruined_portal"]
    with pytest.raises(ValueError):
        curriculum_weights((PracticeScenarioSpec(id="x.y", phase=PhaseId.PORTAL, title="t", skills=("portal.cast",), segments=(SegmentTag.PORTAL,), weight=0),))


def test_spec_validation():
    base = dict(id="x.y", phase=PhaseId.PORTAL, title="t", segments=(SegmentTag.PORTAL,))
    PracticeScenarioSpec(skills=("portal.cast",), **base)
    for bad in ((), ("cast",), ("weird.cast",), ("Portal.Cast",)):
        with pytest.raises(ValidationError):
            PracticeScenarioSpec(skills=bad, **base)
    with pytest.raises(ValidationError):
        PracticeScenarioSpec(skills=("portal.cast",), sim_scenario="no_such_site", **base)
    with pytest.raises(ValidationError):
        PracticeScenarioSpec(skills=("portal.cast",), fact_ids=("V1",), **base)


RECORD = {
    "schema": "rsg-practice/scenario-record@1",
    "run_id": "sc-1",
    "scenario": "fortress.blaze_bunker",
    "phase": "fortress",
    "variant": 2,
    "kit": "fortress",
    "outcome": None,
    "start_server_tick": 4000,
    "success": [{"kind": "inventory_count", "item": "minecraft:blaze_rod", "min": 7, "met": False, "met_at_tick": None}],
    "fail": [{"kind": "event", "event": "death", "met": False}],
    "stats": {"deaths": 0},
    "fact_ids": ["V03", "V04", "V17"],
    "unknown_future_field": 1,
}


async def test_scenario_control_over_a_session():
    sess = FakeOracleSession({
        "scenario.start": lambda a: dict(RECORD, scenario=a["id"], variant=a["variant"]),
        "scenario.status": None,
        "scenario.stop": lambda a: dict(RECORD, outcome="aborted"),
    })
    ctl = TrainingMode(training_ruleset()).with_token(Channel.COMMANDS, lambda tok: PracticeScenarioControl(sess, tok))
    assert isinstance(ctl, ScenarioControl)
    rec = await ctl.start("fortress.blaze_bunker", variant=2, kit="fortress", params={"approach_distance": 24})
    assert rec.run_id == "sc-1" and rec.variant == 2 and not rec.finished and rec.success[0].kind == "inventory_count"
    assert sess.calls[0] == ("scenario.start", {"id": "fortress.blaze_bunker", "variant": 2, "wait_setup": True, "kit": "fortress", "params": {"approach_distance": 24}})
    assert await ctl.status() is None
    stopped = await ctl.stop("done")
    assert stopped.finished and stopped.outcome == "aborted"
    with pytest.raises(KeyError):
        await ctl.start("not.a_scenario")
    assert [op for op, _ in sess.calls] == ["scenario.start", "scenario.status", "scenario.stop"]


async def test_scenario_control_fails_closed():
    with pytest.raises(CapabilityError):
        PracticeScenarioControl(FakeOracleSession())
    sess = FakeOracleSession({"scenario.start": OracleError("cheats_disabled")})
    ctl = TrainingMode(training_ruleset()).with_token(Channel.COMMANDS, lambda tok: PracticeScenarioControl(sess, tok))
    with pytest.raises(NotConfigured):
        await ctl.start("end.arrival")
