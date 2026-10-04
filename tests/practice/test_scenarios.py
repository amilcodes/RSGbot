"""Scenario control over the oracle API and the /rsgp command builders."""

import asyncio
import json
from pathlib import Path

import pytest

from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.events import EventBus, MemorySink
from rsg.core.ruleset import Channel, install_ruleset
from rsg.practice.errors import PracticeBadRequest, PracticeProtocolError
from rsg.practice.events import PracticeScenarioFinished
from rsg.practice.scenarios import (
    PracticeScenarios,
    ScenarioDefinition,
    check_record,
    record_finished,
    rsgp_difficulty,
    rsgp_kit_apply,
    rsgp_locate,
    rsgp_player_reset,
    rsgp_scenario,
    rsgp_scenario_start,
    rsgp_time,
    rsgp_validate,
    rsgp_validate_mark,
)
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_JSON = ROOT / "mods" / "rsg-practice" / "src" / "main" / "resources" / "rsg_practice" / "scenarios.json"


@pytest.fixture
def rs():
    r = practice_rulesets()["validation"]
    install_ruleset(r)
    return r


def test_rsgp_builders():
    assert rsgp_scenario_start("fortress.blaze_bunker", variant=2, kit="fortress", params={"approach_distance": 24, "prebuilt_bunker": False}) == (
        "/rsgp scenario start fortress.blaze_bunker --variant 2 --kit fortress --param approach_distance=24 --param prebuilt_bunker=false"
    )
    assert rsgp_scenario_start("end.arrival", params={"variant_name": "gap"}) == '/rsgp scenario start end.arrival --param variant_name="gap"'
    assert rsgp_scenario("status") == "/rsgp scenario status"
    assert rsgp_kit_apply("dragon", keep=True) == "/rsgp kit apply dragon --keep"
    assert rsgp_locate("bastion_remnant", bastion_type="bridge", max_results=3, radius_chunks=40, dimension="nether") == (
        "/rsgp locate bastion_remnant --type bridge --max 3 --radius 40 --dim nether"
    )
    assert rsgp_player_reset(clear=True, kit="fortress") == "/rsgp player reset --clear --kit fortress"
    assert rsgp_difficulty("easy") == "/rsgp difficulty easy"
    assert rsgp_time(13000) == "/rsgp time 13000" and rsgp_time("dusk") == "/rsgp time dusk"
    assert rsgp_validate("V14") == "/rsgp validate V14"
    assert rsgp_validate("v14_boat_fall", {"height_min": 5}) == '/rsgp validate v14_boat_fall {"height_min":5}'
    assert rsgp_validate_mark("respawn_message_seen", "Respawn point set") == '/rsgp validate mark respawn_message_seen "Respawn point set"'
    assert rsgp_validate_mark("done") == "/rsgp validate mark done"
    assert "\n" not in rsgp_validate_mark("note", "two\nlines")


@pytest.mark.parametrize(
    "bad",
    [
        lambda: rsgp_scenario_start("fortress.blaze_bunker --kit op"),
        lambda: rsgp_scenario_start("x", kit="a b"),
        lambda: rsgp_scenario_start("x", variant=-1),
        lambda: rsgp_scenario_start("x", variant=True),
        lambda: rsgp_scenario_start("x", params={"k": "has space"}),
        lambda: rsgp_scenario_start("x", params={"K y": 1}),
        lambda: rsgp_scenario("delete"),  # type: ignore[arg-type]
        lambda: rsgp_locate("fortress; /op me"),
        lambda: rsgp_locate("fortress", dimension="the_moon"),
        lambda: rsgp_difficulty("peaceful mode"),
        lambda: rsgp_time("teatime"),
        lambda: rsgp_time(-5),
        lambda: rsgp_validate("all\n/stop"),
        lambda: rsgp_validate_mark("Done Now"),
    ],
)
def test_rsgp_builders_refuse_injection(bad):
    with pytest.raises(PracticeBadRequest):
        bad()


def test_check_record():
    rec = {"schema": "rsg-practice/scenario-record@1", "run_id": "r", "scenario": "s", "outcome": None}
    assert check_record(rec) == rec and not record_finished(rec)
    assert record_finished({**rec, "outcome": "timeout"})
    for bad in ([], {"run_id": "r"}, {**rec, "schema": "other@1"}, {**rec, "outcome": "won"}):
        with pytest.raises(PracticeProtocolError):
            check_record(bad)


@pytest.mark.skipif(not SCENARIOS_JSON.exists(), reason="mod resources not present")
def test_definitions_parse_the_mods_catalogue():
    doc = json.loads(SCENARIOS_JSON.read_text(encoding="utf-8"))
    entries = doc["scenarios"] if isinstance(doc, dict) else doc
    defs = [ScenarioDefinition.model_validate(e) for e in entries]
    assert len(defs) >= 23
    ids = {d.id for d in defs}
    assert {"fortress.blaze_bunker", "exit.eye_triangulation", "end.dragon_perch", "portal.lava_pool_cast"} <= ids
    for d in defs:
        assert rsgp_scenario_start(d.id).startswith("/rsgp scenario start ")  # every catalogue id is a valid token


async def test_start_status_stop_reset(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        sc = PracticeScenarios(c)
        defs = await sc.list()
        assert [d.id for d in defs][0] == "fortress.blaze_bunker" and defs[0].implemented
        rec = await sc.start("fortress.blaze_bunker", variant=2, kit="fortress", params={"approach_distance": 30})
        assert rec["outcome"] is None and rec["variant"] == 2 and rec["params"]["approach_distance"] == 30
        assert srv.requests[-1][2] == {"id": "fortress.blaze_bunker", "variant": 2, "wait_setup": True, "kit": "fortress", "params": {"approach_distance": 30}}
        assert (await sc.status())["run_id"] == rec["run_id"]
        again = await sc.reset()
        assert again["run_id"] != rec["run_id"] and again["variant"] == 2
        stopped = await sc.stop("operator")
        assert stopped["outcome"] == "aborted"
        assert sc.cached(again["run_id"])["outcome"] == "aborted"
        # without watch() the reset's abort of the first run was never seen: the cache keeps
        # what it saw (outcome unknown) rather than inventing one
        assert sc.cached(rec["run_id"])["outcome"] is None
        with pytest.raises(PracticeBadRequest):
            await sc.start("Bad Id")
        with pytest.raises(PracticeBadRequest):
            await sc.start("fortress.blaze_bunker", variant=-1)
        assert (await sc.kits())[0]["id"] == "fortress"
        assert (await sc.apply_kit("dragon"))["applied"] == "dragon"
        located = await sc.locate(["bastion_remnant"], dimension="minecraft:the_nether", bastion_type="bridge")
        assert located[0]["bastion_type"] == "bridge"
        assert srv.requests[-1][1] == "structures.locate"
        res = await sc.run_command(rsgp_scenario("status"))
        assert res.result == 1 and srv.commands[-1] == "/rsgp scenario status"
        with pytest.raises(PracticeBadRequest):
            await sc.run_command("/op me")
        sc.close()
        await c.close()


async def test_changes_need_commands(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs))
        sc = PracticeScenarios(c)
        assert (await sc.list())  # reads are fine
        assert await sc.status() is None
        with pytest.raises(PrivilegedChannelForbidden):
            await sc.start("fortress.blaze_bunker")
        with pytest.raises(PrivilegedChannelForbidden):
            await sc.apply_kit("dragon")
        await c.close()


async def test_wait_finished_by_push_and_cache_survives_next_start(rs):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        sc = PracticeScenarios(c, publish=bus.publish)
        await sc.watch()
        first = await sc.start("portal.lava_pool_cast")

        async def finish_later():
            await asyncio.sleep(0.05)
            srv.finish_scenario("success", duration_ticks=900)

        t = asyncio.create_task(finish_later())
        done = await sc.wait_finished(first["run_id"], timeout_s=5, poll_s=2.0)
        await t
        assert done is not None and done["outcome"] == "success" and done["duration_ticks"] == 900
        second = await sc.start("end.dragon_perch")
        srv.finish_scenario("failure", deaths=1)
        assert (await sc.wait_finished(second["run_id"], timeout_s=2))["outcome"] == "failure"
        # the first record is still available although scenario.status now reports the second
        assert (await sc.record(first["run_id"]))["outcome"] == "success"
        assert [e.outcome for e in sink.of(PracticeScenarioFinished)] == ["success", "failure"]
        await c.close()


async def test_wait_finished_polls_without_push_and_never_invents_an_outcome(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        sc = PracticeScenarios(c)
        rec = await sc.start("fortress.blaze_bunker")
        assert await sc.wait_finished(rec["run_id"], timeout_s=0.1, poll_s=0.02) is None
        srv.finish_scenario("timeout")
        assert (await sc.wait_finished(rec["run_id"], timeout_s=1, poll_s=0.02))["outcome"] == "timeout"
        assert await sc.record("unknown-run") is None
        await c.close()
