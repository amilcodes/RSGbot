"""PracticeModDriver: the validation module's driver over the practice oracle."""

import asyncio
import json
from pathlib import Path

import pytest

from rsg.core.clock import GameClock, PauseController, PauseReason, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.events import EventBus, MemorySink
from rsg.core.ruleset import Channel, TimingTier, install_ruleset
from rsg.core.testing import make_composed_body
from rsg.core.units import Dimension
from rsg.practice.events import PracticeExperimentFinished
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets
from rsg.practice.validation_driver import PracticeDriverError, PracticeModDriver, experiment_claim, probe_from_player_state
from rsg.validation.driver import BodyAction, DriverCapability, ValidationDriver
from rsg.validation.errors import DriverCapabilityMissing, GameVersionUnverified, RconError
from rsg.validation.harness import ValidationHarness
from rsg.validation.results import ScenarioRun

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENTS_JSON = ROOT / "mods" / "rsg-practice" / "src" / "main" / "resources" / "rsg_practice" / "experiments.json"


@pytest.fixture
def rs():
    r = practice_rulesets()["validation"]
    install_ruleset(r)
    return r


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += max(s, 0.01)
        await asyncio.sleep(0)


async def test_start_capabilities_and_world(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS, Channel.SEED))
        d = PracticeModDriver(c)
        assert isinstance(d, ValidationDriver)
        assert DriverCapability.EXPERIMENTS not in d.capabilities()  # nothing loaded before start
        info = await d.start()
        assert info.seed == 123456789 and info.difficulty == "easy" and info.level_name == "practice"
        caps = d.capabilities()
        assert {DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.GROUND_TRUTH, DriverCapability.EXPERIMENTS, DriverCapability.INTEGRATED_WORLD} <= caps
        assert DriverCapability.BODY_ACTIONS not in caps and DriverCapability.WORLD_ROTATION not in caps
        assert d.player == "Dev"
        assert set(d.experiments) == {"v14_boat_fall", "v01_bucket_portal"}  # v18 is not implemented in this build
        assert d.supports_experiment("v14_boat_fall") and not d.supports_experiment("v18_water_trap")
        # v01 is semi-automatic with the agent as operator: its Python procedure performs the casts
        assert not d.supports_experiment("v01_bucket_portal") and d.claimed_experiments == {"v14_boat_fall"}
        assert "agent" in d.experiment_exclusions["v01_bucket_portal"]
        assert await d.game_version() == ("1.16.1", f"rsg-practice oracle hello (mod 0.1.0-fake, session {c.session_id})")
        assert d.availability().availability.value == "available"
        reply = await d.command("/time set day")
        assert reply.ok and reply.text == "Executed /time set day"
        assert await d.game_time() == 5678
        probe = await d.probe_player()
        assert probe.health == 20.0 and probe.food == 20 and probe.pos == (12.5, 64.0, -3.2)
        assert probe.dimension is Dimension.OVERWORLD and probe.spawn == (10, 64, -2) and probe.sleeping is False
        with pytest.raises(DriverCapabilityMissing):
            await d.act(BodyAction(kind="use"))
        with pytest.raises(DriverCapabilityMissing):
            await d.new_world(None)
        with pytest.raises(DriverCapabilityMissing):
            d.game_data()
        await d.stop()
        assert not c.connected


async def test_dedicated_server_is_not_integrated(rs):
    async with FakePracticeServer() as srv:
        srv.world.world["dedicated"] = True
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        assert DriverCapability.INTEGRATED_WORLD not in d.capabilities()
        assert (await d.world_info()).seed is None  # no SEED token: redacted
        await d.stop()


async def test_without_commands_no_experiments_or_commands(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs))
        d = PracticeModDriver(c, player="Dev")
        await d.start()
        assert DriverCapability.COMMANDS not in d.capabilities() and DriverCapability.EXPERIMENTS not in d.capabilities()
        assert not d.supports_experiment("v14_boat_fall")
        with pytest.raises(DriverCapabilityMissing):
            await d.command("/kill @e")
        with pytest.raises(DriverCapabilityMissing):
            await d.run_experiment("v14_boat_fall", {})
        await d.stop()


def test_probe_mapping_keeps_unknown_explicit():
    p = probe_from_player_state("Dev", {"name": "Dev", "health": None, "pos": [1, "x", 3], "dimension": "minecraft:nowhere", "spawn_point": None, "food": 17.5})
    assert p.health is None and p.pos is None and p.dimension is None and p.spawn is None and p.food is None
    assert probe_from_player_state("Dev", None).name == "Dev"


async def test_run_experiment_returns_a_scenario_run(rs, tmp_path):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    async with FakePracticeServer(result_dir=tmp_path / "validation_results") as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, publish=bus.publish)
        await d.start()
        run = await d.run_experiment("v14_boat_fall", {"height_min": 7, "origin": [0, 0, 0], "landing_y": 100}, operator=None)
        assert isinstance(run, ScenarioRun)
        assert run.validation_id == "V14" and run.experiment == "v14_boat_fall" and run.driver == "rsg_practice"
        assert len(run.samples) == 3 and run.driver_verdict == "supports" and run.status == "completed"
        sent = [a for _, op, a in srv.requests if op == "validate.run"][0]
        assert sent["params"] == {"height_min": 7} and sent["wait"] is False and sent["player"] == "Dev"
        assert "landing_y" in (run.notes or "") and "origin" in (run.notes or "")
        assert run.evidence_refs[0].endswith(".json") and Path(run.evidence_refs[0]).exists()
        assert d.samples_seen[run.run_id] == 3
        ev = sink.of(PracticeExperimentFinished)[0]
        assert ev.practice_run_id == run.run_id and ev.run_id == "t" and ev.samples == 3 and ev.validation_id == "V14"
        with pytest.raises(ValueError):
            await d.run_experiment("v14_boat_fall", {}, operator="robot")
        await d.stop()


async def test_param_policy_all(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, param_policy="all")
        await d.start()
        run = await d.run_experiment("v14_boat_fall", {"origin": [1, 2, 3]})
        assert [a for _, op, a in srv.requests if op == "validate.run"][0]["params"] == {"origin": [1, 2, 3]}
        assert run.notes is None
        await d.stop()


BARTER = {"id": "v12_booth_barter", "validation_id": "V12", "mode": "semi_automatic", "operator": "either", "scenario": None,
          "procedure": "barter_observer", "fact_ids": ["piglin.barter"], "params": {}, "sample_size": 10, "implemented": True,
          "measures": "pearls, time per ingot"}


async def wait_active(srv: FakePracticeServer, task: "asyncio.Task[object]") -> None:
    while srv.active_experiment is None:
        if task.done():
            task.result()  # surface the failure instead of spinning forever
        await asyncio.sleep(0.01)


async def test_semi_automatic_marks(rs):
    async with FakePracticeServer(auto_finish_experiments=False, experiments=[BARTER]) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        assert not d.supports_experiment("v12_booth_barter")  # semi-automatic needs a human operator attached
        assert DriverCapability.EXPERIMENTS not in d.capabilities()
        d.operator = True
        assert DriverCapability.OPERATOR in d.capabilities() and d.supports_experiment("v12_booth_barter")
        task = asyncio.create_task(d.run_experiment("v12_booth_barter", {}, operator="human"))
        await wait_active(srv, task)
        srv.add_sample({"ingots": 1}, {"pearls": 2})
        assert await d.mark("trade_start") == 1
        await d.mark("done")
        run = await asyncio.wait_for(task, 2)
        assert [m.key for m in run.marks] == ["trade_start", "done"] and run.operator == "human" and run.mode == "semi_automatic"
        assert run.driver_verdict == "inconclusive"
        await d.stop()


async def test_observer_runs_beside_a_python_procedure(rs):
    pie = {"id": "v10_pie_chart", "validation_id": "V10", "mode": "observe_only", "operator": "either", "scenario": None, "procedure": "spawner_ground_truth",
           "fact_ids": ["f3.pie_chart"], "params": {}, "sample_size": 5, "implemented": True,
           "measures": "ground-truth spawner positions/distances and render distance while the Python side reads the pie chart"}
    async with FakePracticeServer(auto_finish_experiments=False, experiments=[pie]) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        assert not d.supports_experiment("v10_pie_chart") and "observe-only" in d.experiment_exclusions["v10_pie_chart"]
        rid = await d.start_observer("v10_pie_chart", {"radius": 3})
        srv.add_sample({}, {"spawners": 2})
        run = await asyncio.wait_for(d.finish_observer(rid), 2)
        assert run.run_id == rid and run.validation_id == "V10" and len(run.samples) == 1 and [m.key for m in run.marks] == ["done"]
        with pytest.raises(KeyError):
            await d.finish_observer(rid)
        await d.stop()


async def test_operator_capability_required_for_marks(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        with pytest.raises(DriverCapabilityMissing):
            await d.mark("done")
        await d.stop()


async def test_experiment_timeout_aborts(rs):
    async with FakePracticeServer(auto_finish_experiments=False) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, experiment_timeout_s=0.1)
        await d.start()
        with pytest.raises(PracticeDriverError) as ei:
            await d.run_experiment("v14_boat_fall", {})
        assert ei.value.code == "timeout" and isinstance(ei.value, RconError)
        assert srv.active_experiment is None and srv.results[-1]["verdict"] == "aborted"
        await d.stop()


async def test_recovers_the_result_after_a_dropped_session(rs, tmp_path):
    clock = FakeClock()
    async with FakePracticeServer(result_dir=tmp_path, auto_finish_experiments=False) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, sleep=clock.sleep)
        await d.start()
        task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
        await wait_active(srv, task)
        srv.add_sample({"height": 5}, {"damage": 0.0})
        await srv.drop_all()  # the game hiccups; the experiment keeps running in-game
        srv.finish_experiment("supports")  # finishes while no session listens: the push is lost
        run = await asyncio.wait_for(task, 3)
        assert run.validation_id == "V14" and len(run.samples) == 1
        assert c.stats.sessions == 2
        await d.stop()


async def test_gives_up_when_the_session_cannot_come_back(rs):
    clock = FakeClock()
    srv = FakePracticeServer(auto_finish_experiments=False)
    await srv.start()
    c = make_client(srv, *client_tokens(rs, Channel.COMMANDS), connect_timeout_s=0.5)
    d = PracticeModDriver(c, sleep=clock.sleep, reconnect_attempts=2)
    await d.start()
    task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
    await wait_active(srv, task)
    await srv.stop()
    with pytest.raises(PracticeDriverError):
        await asyncio.wait_for(task, 5)
    await d.stop()


async def test_wait_ticks_and_stall(rs):
    clock = FakeClock()
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, sleep=clock.sleep, monotonic=clock.monotonic)
        await d.start()

        async def advancing_sleep(s: float) -> None:
            srv.world.world["world_time"] += 5
            await clock.sleep(s)

        d._sleep = advancing_sleep
        await d.wait_ticks(20)
        await d.wait_ticks(0)
        d._sleep = clock.sleep  # the world is paused: time never moves
        with pytest.raises(PracticeDriverError) as ei:
            await d.wait_ticks(20)
        assert ei.value.code == "stalled"
        await d.stop()


async def test_gate_refusal_is_not_configured_and_oracle_failure_is_rcon_error(rs):
    async with FakePracticeServer(gates={"mutate": "cheats_disabled"}) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        with pytest.raises(NotConfigured):
            await d.run_experiment("v14_boat_fall", {})
        srv.world.world = None
        with pytest.raises(RconError):
            await d.game_time()
        await d.stop()


async def test_harness_runs_v14_through_the_practice_driver(rs, tmp_path):
    from rsg.knowledge.facts import load_fact_base

    settings = Settings(paths={"runs_dir": tmp_path / "runs", "validation_results_dir": tmp_path / "vr", "calibration_dir": tmp_path / "cal"})
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        bus = EventBus("t")
        from rsg.validation.harness import build_validation_harness

        h = build_validation_harness(settings, rs, bus, driver=d, facts=load_fact_base(settings))
        assert isinstance(h, ValidationHarness)
        report = await h.run("V14", write=False)
        assert report.status == "evaluated" and report.verdict is not None
        assert report.run_ids and report.run_files
        stored = json.loads(Path(tmp_path / "runs" / "validation" / "V14").rglob("run.json").__next__().read_text())
        assert stored["driver"] == "rsg_practice"
        # V18 is not implemented by this mod build: its Python procedure runs (game version from
        # the oracle hello) and aborts without an operator-built trap box
        rep18 = await h.run("V18", write=False)
        assert rep18.status == "evaluated"
        run18 = json.loads(Path(tmp_path / "runs" / "validation" / "V18").rglob("run.json").__next__().read_text())
        assert run18["status"] == "aborted" and run18["minecraft_version"] == "1.16.1" and "rsg-practice oracle hello" in run18["version_source"]
        # V20 needs PAUSE and FRAMES, which this driver has not got: not_configured, never a fake pass
        rep20 = await h.run("V20", write=False)
        assert rep20.status == "not_configured"
        await d.stop()


@pytest.mark.skipif(not EXPERIMENTS_JSON.exists(), reason="mod resources not present")
async def test_driver_accepts_the_mods_real_experiment_table(rs):
    table = json.loads(EXPERIMENTS_JSON.read_text(encoding="utf-8"))["experiments"]
    for e in table:
        e["implemented"] = True
    async with FakePracticeServer(experiments=table) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        from rsg.validation.scenarios import load_scenarios

        scenarios = load_scenarios()
        # every validation scenario's experiment name is an experiment the mod defines
        assert {sc.experiment for sc in scenarios.values()} == set(d.experiments)
        await d.stop()


@pytest.mark.skipif(not EXPERIMENTS_JSON.exists(), reason="mod resources not present")
async def test_only_self_contained_experiments_are_claimed(rs):
    table = json.loads(EXPERIMENTS_JSON.read_text(encoding="utf-8"))["experiments"]
    for e in table:
        e["implemented"] = True
    async with FakePracticeServer(experiments=table) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        python_side = {"v09_entity_counter", "v10_pie_chart", "v18_water_trap", "v20_pause_frame"}
        agent_operated = {"v01_bucket_portal"}
        needs_human = {"v06_bed_perched_dragon", "v12_booth_barter"}
        for eid in python_side | agent_operated | needs_human:
            assert not d.supports_experiment(eid), eid
        assert d.claimed_experiments == set(d.experiments) - python_side - agent_operated - needs_human
        assert "v14_boat_fall" in d.claimed_experiments and "v21_loot_tables" in d.claimed_experiments
        d.operator = True
        assert needs_human <= d.claimed_experiments and not (python_side & d.claimed_experiments)
        await d.stop()


def test_experiment_claim_rules():
    base = {"id": "vx", "implemented": True, "mode": "automatic", "operator": "none", "measures": ""}
    assert experiment_claim(base, human_operator=False) is None
    assert experiment_claim({**base, "implemented": False}, human_operator=True) is not None
    assert experiment_claim({**base, "mode": "not_applicable"}, human_operator=True) is not None
    assert experiment_claim({**base, "measures": "x; frame diffs are done by the Python side"}, human_operator=True) is not None
    assert experiment_claim({**base, "mode": "weird"}, human_operator=True) is not None


async def test_procedure_path_reports_the_hello_version(rs):
    from rsg.validation.scenarios import get_scenario

    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        run = await get_scenario("V18").run(d)  # not implemented by the fake mod: Python procedure
        assert run.driver == "rsg_practice" and run.minecraft_version == "1.16.1" and run.status == "aborted"
        assert "rsg-practice oracle hello" in (run.version_source or "")
        await d.stop()


async def test_game_version_unverified_without_hello_version(rs):
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c)
        await d.start()
        c._last_hello = c._last_hello.model_copy(update={"minecraft_version": None})
        with pytest.raises(GameVersionUnverified):
            await d.game_version()
        await d.stop()


async def test_pause_controller_wraps_the_subject_body(rs, monkeypatch):
    clock = GameClock()
    body, act = make_composed_body(clock=clock)
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, body=body)
        assert DriverCapability.PAUSE in d.capabilities()
        ctl = d.pause_controller(PauseVariant.ESC_MENU)
        assert isinstance(ctl, PauseController) and ctl.ruleset is rs
        await ctl.pause(PauseReason.AIM_CHECK)
        assert ctl.paused and "pause" in [n for n, _ in act.calls]
        await ctl.resume()
        assert not ctl.paused and "resume" in [n for n, _ in act.calls]
        # a body-less driver has no PAUSE, so V20 reports not_configured rather than pausing some other way
        with pytest.raises(DriverCapabilityMissing):
            PracticeModDriver(c).pause_controller(PauseVariant.ESC_MENU)
        realtime = rs.model_copy(update={"timing_tier": TimingTier.REALTIME})
        monkeypatch.setattr("rsg.practice.validation_driver.active_ruleset", lambda: realtime)
        with pytest.raises(RulesetViolation):
            d.pause_controller(PauseVariant.ESC_MENU)


async def test_malformed_frame_and_busy_are_rcon_errors(rs):
    for inject in ("garbage", "busy"):
        async with FakePracticeServer(auto_finish_experiments=False) as srv:
            c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
            d = PracticeModDriver(c, reconnect_attempts=0)
            await d.start()
            task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
            await wait_active(srv, task)
            if inject == "garbage":
                srv.send_raw("this is not json")
            else:
                srv.fail_session("busy")
            with pytest.raises(RconError) as ei:
                await asyncio.wait_for(task, 3)
            assert isinstance(ei.value, PracticeDriverError) and ei.value.code in ("protocol_error", "busy")
            await d.stop()


async def test_malformed_frame_is_recovered_by_reconnecting(rs):
    clock = FakeClock()
    async with FakePracticeServer(auto_finish_experiments=False) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, sleep=clock.sleep)
        await d.start()
        task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
        await wait_active(srv, task)
        srv.send_raw("{broken")
        while c.stats.sessions < 2:  # the driver reconnects and re-subscribes
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        while not any(s.channels for s in srv.sessions if not s.closed):
            await asyncio.sleep(0.01)
        srv.finish_experiment("supports")
        run = await asyncio.wait_for(task, 3)
        assert run.driver_verdict == "supports"
        await d.stop()


async def test_harness_reports_a_broken_session_as_error(rs, tmp_path):
    from rsg.knowledge.facts import load_fact_base
    from rsg.validation.harness import build_validation_harness

    settings = Settings(paths={"runs_dir": tmp_path / "runs", "validation_results_dir": tmp_path / "vr", "calibration_dir": tmp_path / "cal"})
    async with FakePracticeServer(auto_finish_experiments=False) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, reconnect_attempts=0)
        await d.start()
        h = build_validation_harness(settings, rs, EventBus("t"), driver=d, facts=load_fact_base(settings))

        async def break_it() -> None:
            while srv.active_experiment is None:
                await asyncio.sleep(0.01)
            srv.send_raw("not json at all")

        breaker = asyncio.create_task(break_it())
        report = await asyncio.wait_for(h.run("V14", runs=1, write=False), 5)
        await breaker
        assert report.status == "error" and "protocol_error" in (report.detail or "")
        await d.stop()


async def test_finished_but_unreadable_result_fails_fast(rs):
    clock = FakeClock()
    async with FakePracticeServer(auto_finish_experiments=False) as srv:  # no result_dir: the path is relative and absent
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, sleep=clock.sleep, monotonic=clock.monotonic, experiment_timeout_s=3600)
        await d.start()
        task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
        await wait_active(srv, task)
        await srv.drop_all()
        srv.finish_experiment("supports")  # the push goes nowhere and is never resent
        with pytest.raises(PracticeDriverError) as ei:
            await asyncio.wait_for(task, 3)
        assert ei.value.code == "result_unreadable" and "supports" in str(ei.value)
        assert not any(op == "validate.abort" for _, op, _ in srv.requests)  # no pointless abort after waiting
        await d.stop()


async def test_recovered_result_is_seed_redacted_and_resolved_against_the_game_dir(rs, tmp_path):
    clock = FakeClock()
    rel = Path("rsg-practice") / "validation_results"
    async with FakePracticeServer(auto_finish_experiments=False, result_dir=tmp_path / rel) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS), game_dir=tmp_path)
        d = PracticeModDriver(c, sleep=clock.sleep)
        await d.start()
        task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
        await wait_active(srv, task)
        await srv.drop_all()
        doc = srv.finish_experiment("supports")
        # the mod reports the path relative to its game directory
        srv.results[-1]["path"] = str(Path(srv.results[-1]["path"]).relative_to(tmp_path))
        run = await asyncio.wait_for(task, 3)
        assert doc["world"]["seed"] == 123456789 and run.world.seed is None  # no SEED token: redacted
        assert c.stats.redacted_seeds >= 1
        await d.stop()


async def test_ruleset_sentinel_mid_run_is_not_configured_without_reconnecting(rs):
    clock = FakeClock()
    async with FakePracticeServer(auto_finish_experiments=False) as srv:
        c = make_client(srv, *client_tokens(rs, Channel.COMMANDS))
        d = PracticeModDriver(c, sleep=clock.sleep)
        await d.start()
        task = asyncio.create_task(d.run_experiment("v14_boat_fall", {}))
        await wait_active(srv, task)
        hellos = len(srv.hellos)
        srv.ruleset_sentinel()
        with pytest.raises(NotConfigured) as ei:
            await asyncio.wait_for(task, 3)
        assert getattr(ei.value, "code", None) == "ruleset_run" and not isinstance(ei.value, RconError)
        assert len(srv.hellos) == hellos  # no reconnect attempt to an instance a ruleset run owns
        with pytest.raises(NotConfigured):
            await c.connect()
        assert len(srv.hellos) == hellos
        await d.stop()
