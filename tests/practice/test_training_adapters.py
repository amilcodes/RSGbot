"""Training adapters: label source, sync stepper (TrainingMode-only), scenario control, clock sync."""

import ast
from pathlib import Path

import pytest

from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.provenance import Provenance
from rsg.core.ruleset import Channel, install_ruleset
from rsg.core.testing import build_test_harness
from rsg.training.actions import ActionChunk, PolicyAction
from rsg.training.label_source import LabelSource, collect
from rsg.training.scenarios import ScenarioControl
from rsg.training.stepping import PracticeTickStepper, SteppingConflict, SyncStepper
from rsg.training.testing import practice_label_message
from rsg.training.training_mode import TrainingMode
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets
from rsg.practice.training import DEFAULT_MAX_STEP, PracticeTrainingLink, practice_label_source, practice_scenario_control, practice_tick_stepper

PKG = Path(__file__).resolve().parents[2] / "rsg" / "practice"
TICK_ON = {"tick": None}


@pytest.fixture
def mode():
    rs = practice_rulesets()["training"]
    install_ruleset(rs)
    return TrainingMode(rs)


def link_for(srv: FakePracticeServer, mode: TrainingMode, **cfg) -> PracticeTrainingLink:
    return PracticeTrainingLink(mode, config=srv.client_config(**cfg), env=srv.env())


async def test_stepper_over_the_session(mode):
    async with FakePracticeServer(gates=TICK_ON) as srv:
        link = link_for(srv, mode)
        stepper = link.stepper()
        assert isinstance(stepper, PracticeTickStepper) and isinstance(stepper, SyncStepper)
        assert stepper.max_step == DEFAULT_MAX_STEP
        assert link.client.holds(Channel.SYNC_STEPPING)
        with pytest.raises(SteppingConflict):
            await stepper.step(1)  # not frozen: the mod answers conflict
        st = await stepper.freeze()
        assert st.frozen
        res = await stepper.step(3)
        assert res.stepped == 3 and res.lockstep is True and res.frame is not None
        obs = await stepper.step_observe(1)
        assert obs.step.stepped == 1 and obs.snapshot is not None and obs.snapshot["server_tick"] == res.server_tick + 1
        sent = [a for _, op, a in srv.requests if op == "tick.step"][1]
        assert sent == {"n": 3, "wait": True, "timeout_ms": 60000, "lockstep": True, "await_frame": True}
        assert (await stepper.unfreeze()).frozen is False
        await link.close()


async def test_stepped_env_end_to_end(mode):
    h = build_test_harness()
    async with FakePracticeServer(gates=TICK_ON) as srv:
        link = link_for(srv, mode)
        stepper = link.stepper()
        async with mode.env(h.body, stepper) as env:
            t0 = await env.reset()
            assert t0.snapshot is not None and t0.teacher is not None and t0.teacher.provenance is Provenance.PRIVILEGED
            t1 = await env.step(ActionChunk.of(PolicyAction(), PolicyAction()))
            assert t1.ticks == 2 and t1.step is not None and t1.step.stepped == 1
            assert srv.tick["frozen"] is True
        assert srv.tick["frozen"] is False  # the env unfreezes on exit
        await link.close()


async def test_tick_gate_refusal_is_not_configured(mode):
    async with FakePracticeServer() as srv:  # tick gate: tick_disabled
        link = link_for(srv, mode)
        with pytest.raises(NotConfigured):
            await link.stepper().freeze()
        await link.close()


async def test_max_step_from_the_mod_config(mode, tmp_path):
    import json

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "rsg-practice.json").write_text(json.dumps({"dev_mode": True, "tick": {"enabled": True, "max_step": 20}}))
    async with FakePracticeServer(gates=TICK_ON) as srv:
        link = link_for(srv, mode, game_dir=tmp_path)
        stepper = link.stepper()
        assert stepper.max_step == 20
        with pytest.raises(ValueError):
            await stepper.step(21)
        assert link.stepper(max_step=5).max_step == 5
        await link.close()


async def test_stepping_needs_the_training_mode_token():
    teacher = practice_rulesets()["teacher"]
    install_ruleset(teacher)
    with pytest.raises(RulesetViolation):
        TrainingMode(teacher)
    async with FakePracticeServer(gates=TICK_ON) as srv:
        c = make_client(srv, *client_tokens(teacher, Channel.TEACHER_LABELS))
        with pytest.raises(PrivilegedChannelForbidden):
            await c.request("tick.freeze")
        with pytest.raises(PrivilegedChannelForbidden):
            await c.subscribe(["tick"])
        assert srv.tick["frozen"] is False
        await c.close()


def test_package_never_mints_sync_stepping():
    sites = []
    for path in PKG.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "require":
                for arg in node.args:
                    if isinstance(arg, ast.Attribute) and arg.attr == "SYNC_STEPPING":
                        sites.append(path.name)
    assert sites == []


async def test_label_source_and_clock(mode):
    async with FakePracticeServer() as srv:
        link = link_for(srv, mode)
        src = link.labels(configure={"every_n_frames": 2})
        assert isinstance(src, LabelSource)
        await src.start()
        assert srv.label_settings["every_n_frames"] == 2
        for f in (10, 12, 14):
            srv.publish("labels", practice_label_message(f, boxes=[{"cls": "lava", "id": None, "uuid": None, "block": "minecraft:lava", "pos": [1, 2, 3],
                                                                   "bbox": [1, 2, 30, 40], "bbox_clipped": [1, 2, 30, 40], "depth": 5.0, "vis": 1.0, "attrs": {}}]))
        frames = await collect(src, limit=3, timeout_s=1)
        assert [f.frame for f in frames] == [10, 12, 14] and len(frames[0].boxes) == 1
        await src.close()
        assert "labels" not in link.client.subscribed
        clock = await link.clock(rounds=3)
        assert len(clock.samples) == 3 and clock.uncertainty_ns >= 0
        await link.close()


async def test_teacher_label_source_without_training_mode():
    teacher = practice_rulesets()["teacher"]
    install_ruleset(teacher)
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(teacher))
        src = practice_label_source(c, teacher.require(Channel.TEACHER_LABELS))
        srv_task_frame = 77
        await src.start()
        srv.publish_labels(srv_task_frame)
        fr = await src.next_frame(timeout_s=1)
        assert fr is not None and fr.frame == 77
        await c.close()
        assert await src.next_frame(timeout_s=1) is None  # the session ended


async def test_scenario_control(mode):
    async with FakePracticeServer() as srv:
        link = link_for(srv, mode)
        ctl = link.scenarios()
        assert isinstance(ctl, ScenarioControl)
        rec = await ctl.start("fortress.blaze_bunker", variant=1)
        assert rec.scenario == "fortress.blaze_bunker" and not rec.finished and rec.variant == 1
        srv.finish_scenario("success")
        st = await ctl.status()
        assert st is not None and st.finished and st.outcome == "success"
        rec2 = await ctl.start("end.dragon_perch")
        stopped = await ctl.stop("episode budget")
        assert stopped.run_id == rec2.run_id and stopped.outcome == "aborted"
        await link.close()


async def test_scenario_control_factory_grants_commands():
    teacher = practice_rulesets()["teacher"]
    install_ruleset(teacher)
    async with FakePracticeServer() as srv:
        c = make_client(srv, *client_tokens(teacher))
        assert not c.holds(Channel.COMMANDS)
        ctl = practice_scenario_control(c, teacher.require(Channel.COMMANDS))
        assert c.holds(Channel.COMMANDS)
        assert (await ctl.start("portal.lava_pool_cast")).scenario == "portal.lava_pool_cast"
        await c.close()


async def test_link_seed_option(mode):
    async with FakePracticeServer() as srv:
        with_seed = PracticeTrainingLink(mode, config=srv.client_config(), env=srv.env(), seed=True)
        plain = link_for(srv, mode)
        assert (await with_seed.client.state_world())["seed"] == 123456789
        assert (await plain.client.state_world())["seed"] is None
        await with_seed.close()
        await plain.close()


async def test_tick_commands_need_the_training_mode_token(mode):
    async with FakePracticeServer(gates=TICK_ON) as srv:
        link = link_for(srv, mode)
        link.scenarios()  # COMMANDS
        with pytest.raises(PrivilegedChannelForbidden):
            await link.client.world_command("/rsgp tick freeze")  # COMMANDS alone never steps the game
        link.stepper()  # SYNC_STEPPING, minted by TrainingMode
        await link.client.world_command("/rsgp tick freeze")
        assert srv.commands == ["/rsgp tick freeze"]
        await link.close()


def test_untested_markers():
    from rsg.practice.eval_source import PracticeClientOracleSource
    from rsg.practice.scenarios import PracticeScenarios

    for obj in (PracticeTrainingLink, practice_tick_stepper, PracticeClientOracleSource, PracticeScenarios):
        assert getattr(obj, "__rsg_untested__", None), obj
    assert "tick.enabled" in PracticeTrainingLink.__rsg_untested__


def test_tick_stepper_factory_uses_the_mode():
    rs = practice_rulesets()["training"]
    install_ruleset(rs)
    mode = TrainingMode(rs)
    from rsg.practice.client import PracticeOracleClient

    c = PracticeOracleClient(*client_tokens(rs))
    s = practice_tick_stepper(mode, c, max_step=8, await_frame=False)
    assert s.max_step == 8 and s.await_frame is False and c.holds(Channel.SYNC_STEPPING)
