"""Operator pause in a live segment attempt (offline: FakePracticeServer + PixelBody over the FakeClient).

* an attempt does not start while paused (the game is not activated);
* mid-attempt: input stops (nothing sent while paused), the game is never activated while
  paused, the attempt continues after the resume and passes; the paused IGT is not charged to
  the budget and the frozen-world watchdog does not end it as 'stuck';
* the oracle tick freeze is refused for VALIDATION / VALIDATOR and the reason recorded;
* rsg.live.macos.activate_game refuses while paused; the Terminal job timeout excludes the pause.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from rsg.core.config import PathsConfig, Settings
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.live.arena import PracticeArena
from rsg.live.director import DirectorOptions, SegmentDirector
from rsg.live.operator import OracleTickFreezer
from rsg.shell.fakes import game_window
from rsg.shell.operator_pause import STATE_DIR_ENV, OperatorGate, OperatorPause

from .test_segment_harness import SCENARIO, _fake_body_factory, _spec

LOG_ITEM = {"slot": 0, "item": "minecraft:oak_log", "count": 1, "damage": 0, "max_damage": 0, "nbt": None}


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "rsg_state"))


async def _run(tmp_path: Path, spec: Any, flag: OperatorPause, script: Any, **opt: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    from rsg.practice.testing import FakePracticeServer, FakeWorld, default_player

    player = default_player()
    player.update({"inventory": [], "armor_slots": {"head": None, "chest": None, "legs": None, "feet": None}, "offhand": None})
    world = FakeWorld(player=player)
    holder: dict[str, Any] = {"activations": []}
    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, tier=TimingTier.PAUSE, run_id="test-operator"))
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration", runs_dir=tmp_path / "runs"))
    factory = _fake_body_factory(holder)

    def body_factory(*a: Any, **kw: Any) -> Any:
        body = factory(*a, **kw)
        holder["body"] = body
        holder["focus"] = body.controller.focus.probe
        return body

    def activate() -> dict[str, Any]:  # brings "the game" to the front: the fake focus probe
        holder["activations"].append((time.monotonic(), flag.is_paused()))
        if "focus" in holder:
            holder["focus"].focus(game_window(content_px=holder["client"].size))
        return {"ok": True}

    async with FakePracticeServer(world=world, scenarios=[SCENARIO]) as server:
        from rsg.practice import PracticeOracleClient

        client = PracticeOracleClient(rs.require(Channel.MINEFLAYER_STATE_FULL), rs.require(Channel.COMMANDS), config=server.client_config(), env=server.env())
        arena = PracticeArena(client)
        # the fake client and the fake oracle world are independent (their F3 and player state disagree):
        # the per-profile calibration gate is exercised on its own (test_calibration_gate_refuses_an_attempt)
        opt.setdefault("calibrate", False)
        options = DirectorOptions(out_root=tmp_path / "segments", operator_log=tmp_path / "operator_log.md", sample_period_s=0.2, frame_period_s=1.0, halt_grace_s=10.0, **opt)
        director = SegmentDirector(spec, settings, rs, arena=arena, options=options, body_factory=body_factory, activate=activate, operator_gate=OperatorGate(flag, poll_s=0.01))
        holder["t0"] = time.monotonic()
        bg = asyncio.create_task(script(world, holder))
        try:
            attempt = await director.run()
        finally:
            bg.cancel()
        holder["director"] = director
    return attempt, holder


def _input_events(holder: dict[str, Any]) -> list[Any]:
    return [e for e in holder["client"].backend.events if e[0] in ("key_down", "mouse_down", "move_relative", "move_to")]


@pytest.mark.parametrize("world_runs", [True, False], ids=["world_runs", "world_frozen"])
async def test_a_mid_attempt_pause_stops_input_and_the_attempt_continues(tmp_path: Path, world_runs: bool) -> None:
    """Paused after the operator clicked another app: nothing can be pressed. The world either runs
    on (pauseOnLostFocus:false: its IGT is not charged) or stands still (frozen_limit_s=1 s would
    end the attempt as 'stuck' if the watchdog ran during the pause)."""
    flag = OperatorPause(tmp_path / "flag.json")
    marks: dict[str, Any] = {}

    async def script(world: Any, holder: dict[str, Any]) -> None:
        async def igt() -> None:
            while True:
                await asyncio.sleep(0.05)
                if world_runs or not flag.is_paused():
                    world.world["igt_ticks"] += 1

        task = asyncio.create_task(igt())
        try:
            while "client" not in holder:
                await asyncio.sleep(0.05)
            await asyncio.sleep(1.5)
            holder["focus"].blur()  # the operator clicks another app ...
            flag.set_paused("user_input")  # ... and the daemon saw the click
            marks["paused_at"] = time.monotonic()
            await asyncio.sleep(0.4)
            marks["n_in"] = len(_input_events(holder))
            await asyncio.sleep(1.6)
            marks["n_out"] = len(_input_events(holder))
            flag.clear()
            marks["resumed_at"] = time.monotonic()
            await asyncio.sleep(1.0)
            world.player["inventory"] = [LOG_ITEM]
            await asyncio.sleep(30)
        finally:
            task.cancel()

    attempt, holder = await _run(tmp_path, _spec(wall_budget_s=12.0), flag, script, frozen_limit_s=1.0)
    assert attempt["outcome"] == "passed", attempt
    assert marks["n_in"] == marks["n_out"]  # nothing sent while paused
    during = [t for t, _ in holder["activations"] if marks["paused_at"] <= t < marks["resumed_at"]]
    assert during == [] and not any(p for _, p in holder["activations"])  # never activated while paused
    assert any(t >= marks["resumed_at"] for t, _ in holder["activations"])  # re-activated on resume
    op = attempt["operator_pauses"]
    assert op["count"] == 1 and op["intervals"][0]["reason"] == "user_input"
    mode = op["intervals"][0]["mode"]  # nothing pressed: the game was not in front (or a think pause already held the world)
    assert mode.startswith("none: the game is not frontmost") or mode.startswith("already paused"), mode
    assert "SYNC_STEPPING" in op["tick_freeze"] and "validator" in op["tick_freeze"]
    assert op["wall_excluded_s"] > 1.5
    # running: ~2 s of IGT during the 2 s pause is not charged; frozen: only what ran while the
    # resume sequence (activation, re-capture) was still holding the agent back
    assert (op["igt_excluded_s"] > 1.0) if world_runs else (op["igt_excluded_s"] < 1.0)
    log = (tmp_path / "operator_log.md").read_text()
    assert "operator pause (user_input)" in log and "operator resume" in log and "oracle tick freeze not used" in log
    assert not holder["client"].keys_down


async def test_an_in_front_pause_freezes_with_the_in_game_pause_and_is_not_stuck(tmp_path: Path) -> None:
    flag = OperatorPause(tmp_path / "flag.json")

    async def script(world: Any, holder: dict[str, Any]) -> None:
        async def igt() -> None:  # a single-player world stops while the pause menu is shown
            while True:
                await asyncio.sleep(0.05)
                if "client" in holder and not holder["client"].paused:
                    world.world["igt_ticks"] += 1

        task = asyncio.create_task(igt())
        try:
            while "client" not in holder:
                await asyncio.sleep(0.05)
            await asyncio.sleep(1.5)
            flag.set_paused("hotkey")  # pressed while Minecraft is in front
            await asyncio.sleep(2.5)  # > frozen_limit_s with the world frozen
            holder["screen_while_paused"] = holder["client"].screen
            flag.clear()
            await asyncio.sleep(1.0)
            world.player["inventory"] = [LOG_ITEM]
            await asyncio.sleep(30)
        finally:
            task.cancel()

    attempt, holder = await _run(tmp_path, _spec(wall_budget_s=12.0), flag, script, frozen_limit_s=1.0)
    assert attempt["outcome"] == "passed", attempt
    assert holder["screen_while_paused"] == "pause_menu"
    iv = attempt["operator_pauses"]["intervals"][0]
    assert iv["reason"] == "hotkey" and iv["mode"].startswith("in-game pause") and "re-captured" in iv["resume"]
    assert attempt["pauses"]["by_reason"].get("operator", 0) > 1.0  # accounted by the PauseController


async def test_an_attempt_does_not_start_while_paused(tmp_path: Path) -> None:
    flag = OperatorPause(tmp_path / "flag.json")
    flag.set_paused("cli")
    marks: dict[str, Any] = {}

    async def script(world: Any, holder: dict[str, Any]) -> None:
        await asyncio.sleep(1.0)
        marks["cleared"] = time.monotonic()
        flag.clear()
        await asyncio.sleep(1.5)
        world.player["inventory"] = [LOG_ITEM]
        await asyncio.sleep(30)

    attempt, holder = await _run(tmp_path, _spec(wall_budget_s=12.0), flag, script)
    assert attempt["outcome"] == "passed", attempt
    assert holder["activations"] and all(t >= marks["cleared"] for t, _ in holder["activations"])
    assert "waiting: operator pause is on" in (tmp_path / "operator_log.md").read_text()


def test_tick_freeze_is_refused_for_the_validator_role() -> None:
    install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, tier=TimingTier.PAUSE, run_id="t"))

    class Client:
        def __init__(self, holds: bool) -> None:
            self._holds = holds
            self.ops: list[str] = []

        def holds(self, ch: Channel) -> bool:
            return self._holds and ch is Channel.SYNC_STEPPING

        async def call(self, op: str) -> dict[str, Any]:
            self.ops.append(op)
            return {}

    ok, why = OracleTickFreezer(type("A", (), {"client": Client(False)})()).available()
    assert not ok and "SYNC_STEPPING" in why and "validator in validation" in why
    cl = Client(True)
    fz = OracleTickFreezer(type("A", (), {"client": cl})())
    assert fz.available()[0]
    asyncio.run(fz.freeze())
    asyncio.run(fz.unfreeze())
    assert cl.ops == ["tick.freeze", "tick.unfreeze"]


def test_activate_game_refuses_while_paused(tmp_path: Path) -> None:
    from rsg.live.macos import GameWin, activate_game

    OperatorPause().set_paused("hotkey")
    res = activate_game(GameWin(1, 2, "Minecraft* 1.16.1 RSG PRACTICE"))
    assert res["ok"] is False and res.get("operator_paused") is True


def test_terminal_job_timeout_excludes_the_pause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from rsg.live import terminal

    OperatorPause().set_paused("cli")

    def fake_open(argv: list[str], check: bool = True) -> Any:
        job = Path(argv[-1]).parent

        def finish() -> None:
            time.sleep(1.0)
            (job / "rc").write_text("0")

        threading.Thread(target=finish, daemon=True).start()
        return None

    monkeypatch.setattr(terminal.subprocess, "run", fake_open)
    res = terminal.run_in_terminal(["true"], jobs_dir=tmp_path / "jobs", timeout_s=0.4)
    assert res["timed_out"] is False and res["rc"] == 0

