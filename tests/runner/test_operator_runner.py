"""Operator pause in the runner (ruleset runs: no oracle) and the ``rsg operator`` CLI.

* ``run_agent`` starts the operator pause coordinator for a pixel body (with the run's
  PauseController, no activator: the resume waits for the operator to bring the game back)
  and stops it before the body;
* in a ruleset run the world is frozen by the in-game pause only, and the run never resumes
  the world while operator-paused (the executive's resume waits at the gate);
* ``rsg operator pause|resume|status|stop``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rsg.bodies.pixel import operator as pixel_operator
from rsg.bodies.pixel.testing import FAST_FREEZE, FAST_TUNING, build_fake_rig, gain_for
from rsg.core.clock import PauseController
from rsg.core.config import PathsConfig, Settings
from rsg.core.observation import F3Readout, ObsChannel, Reading
from rsg.core.provenance import Provenance
from rsg.core.testing import RecordingActuator, ScriptedSource, make_composed_body
from rsg.core.units import Dimension, Vec3
from rsg.runner import wiring
from rsg.runner.wiring import RunOptions, run_agent
from rsg.shell.operator_pause import STATE_DIR_ENV, OperatorGate, OperatorPause


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "rsg_state"))


# -- run_agent wiring ----------------------------------------------------------------------------------------


class _FakeEvaluator:
    def __init__(self) -> None:
        self.process: Any = object()
        self.error = None
        self.exit_code = 0
        self.command = ["python", "-m", "rsg.eval", "during"]

    @classmethod
    def for_run(cls, *a: Any, **kw: Any) -> "_FakeEvaluator":
        return cls()

    def start(self) -> bool:
        return True

    def early_exit_error(self) -> None:
        return None

    def stop(self, timeout_s: float = 30.0) -> int:
        return 0

    def status_note(self) -> str:
        return ""


class _FakeSentinel:
    def __init__(self, game_dir: Path, run_id: str) -> None:
        self.game_dir, self.created = Path(game_dir), False

    def create(self) -> None:
        self.created = True

    def remove(self) -> bool:
        return True


async def test_run_agent_starts_and_stops_the_coordinator_for_a_pixel_body(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    seen: dict[str, Any] = {"order": []}

    def f3(frame: Any, stamp: Any) -> Reading[Any]:
        return Reading.ok(F3Readout(xyz=Vec3(0.5, 64.0, 0.5), dimension=Dimension.OVERWORLD, raw_lines=("Minecraft 1.16.1",)), provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="test.f3")

    async def build_body(kind, settings, ruleset, clock, bus, options, facts, latency):  # noqa: ANN001
        body, _ = make_composed_body(clock=clock, actuator=RecordingActuator(), sources=[ScriptedSource(ObsChannel.F3, fn=f3)])
        orig_stop = body.stop

        async def stop() -> None:
            seen["order"].append("body.stop")
            await orig_stop()

        body.stop = stop  # type: ignore[method-assign]
        return body

    class FakeCoordinator:
        def start(self) -> None:
            seen["order"].append("coordinator.start")

        async def stop(self) -> None:
            seen["order"].append("coordinator.stop")

    def maybe(body: Any, **kw: Any) -> FakeCoordinator:
        seen["kw"] = kw
        return FakeCoordinator()

    async def no_selftest(*a: Any, **kw: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(pixel_operator, "maybe_coordinator", maybe)
    monkeypatch.setattr(wiring, "practice_preflight", lambda settings, bus=None: None)
    monkeypatch.setattr(wiring, "client_settings_preflight", lambda settings, bus=None: None)
    monkeypatch.setattr(wiring, "require_game_dir", lambda settings: game)
    monkeypatch.setattr(wiring, "RulesetSentinel", _FakeSentinel)
    monkeypatch.setattr(wiring, "install_guards", lambda rs, settings: {"fake": True})
    monkeypatch.setattr(wiring, "EvaluatorProcess", _FakeEvaluator)
    monkeypatch.setattr(wiring, "run_postrun", lambda cmd, **kw: (0, "verified"))
    monkeypatch.setattr(wiring, "_build_body", build_body)
    monkeypatch.setattr(wiring, "_pixel_selftest", no_selftest)
    monkeypatch.setattr(wiring, "EVALUATOR_GRACE_S", 0.0)
    settings = Settings.load(env={"RSG__PATHS__RUNS_DIR": str(tmp_path / "runs"), "RSG__PATHS__LESSONS_DIR": str(tmp_path / "lessons"), "RSG__PATHS__MINECRAFT_DIR": str(game), "RSG__MODELS__STRATEGIST_PROVIDER": "none"})
    await asyncio.wait_for(run_agent(RunOptions(mode="ruleset", body="pixel", run_id="op-1", max_steps=2), settings), timeout=120)
    assert seen["order"][0] == "coordinator.start"
    assert seen["order"].index("coordinator.stop") < seen["order"].index("body.stop")
    assert isinstance(seen["kw"]["agent_pause"], PauseController)
    assert "activate" not in seen["kw"]  # a ruleset run never brings the game forward itself


# -- ruleset-run semantics ----------------------------------------------------------------------------------


async def test_ruleset_run_freezes_in_game_and_never_resumes_while_paused(tmp_path):
    flag = OperatorPause(tmp_path / "flag.json")
    rig = build_fake_rig(settings=Settings(paths=PathsConfig(calibration_dir=tmp_path / "cal")), freeze_tuning=FAST_FREEZE, tuning=FAST_TUNING, aim_gain=gain_for(), operator_gate=OperatorGate(flag, poll_s=0.01))
    await rig.body.start()
    try:
        pc = rig.pause_controller()
        coord = pixel_operator.maybe_coordinator(rig.body, agent_pause=pc, poll_s=0.01, retry_s=0.02)
        assert coord is not None
        await rig.body.observe()
        flag.set_paused("hotkey")
        await coord.step()
        assert rig.client.screen == "pause_menu" and pc.paused  # the in-game pause, accounted (reason operator)
        # the executive tries to resume (Executive._ensure_running) while the operator still has the Mac
        resume = asyncio.create_task(pc.resume())
        await asyncio.sleep(0.15)
        assert not resume.done() and rig.client.screen == "pause_menu"
        flag.clear()
        await asyncio.sleep(0.1)
        assert rig.client.screen == "pause_menu"  # the flag alone does not reopen the gate
        await coord.step()  # the coordinator resumes, re-primes and re-captures first
        await asyncio.wait_for(resume, 2.0)
        assert rig.client.screen == "in_game" and not pc.paused
        assert pc.accountant.by_reason().get("operator", 0.0) > 0.0
    finally:
        await rig.body.stop()


# -- CLI --------------------------------------------------------------------------------------------------------


def test_operator_cli_pause_resume_status(tmp_path):
    from rsg.cli import app

    r = CliRunner()
    out = r.invoke(app, ["operator", "status"])
    assert out.exit_code == 0 and json.loads(out.output)["paused"] is False
    out = r.invoke(app, ["operator", "pause"])
    assert out.exit_code == 0
    st = json.loads(out.output)
    assert st["paused"] is True and st["state"]["reason"] == "cli" and st["file"].startswith(str(tmp_path))
    assert OperatorPause().is_paused()
    out = r.invoke(app, ["operator", "resume"])
    assert out.exit_code == 0 and json.loads(out.output)["paused"] is False
    out = r.invoke(app, ["operator", "stop"])
    assert out.exit_code == 0 and json.loads(out.output)["running"] is False


def test_docs_name_both_hotkeys():
    root = Path(__file__).resolve().parents[2]
    for doc in ("docs/ENABLING.md", "docs/modules/body_pixel.md"):
        text = root.joinpath(doc).read_text()
        assert "Ctrl+Alt+Shift+P" in text and "Ctrl+Alt+Shift+K" in text, doc
