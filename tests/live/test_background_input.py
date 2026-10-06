"""``python -m rsg.live run SEGMENT --background``: the background-input wiring (no game, no OS input)."""

from __future__ import annotations

import asyncio

import pytest

from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.live import background as bgmod
from rsg.live.__main__ import parser
from rsg.live.director import DirectorOptions
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client
from rsg.shell.operator_pause import OperatorPause


@pytest.fixture
def rs() -> Ruleset:
    r = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, run_id="test-background")
    install_ruleset(r)
    return r


@pytest.fixture(autouse=True)
def operator_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RSG_OPERATOR_DIR", str(tmp_path / "operator"))
    return tmp_path / "operator"


def test_flag_and_record_default():
    a = parser().parse_args(["run", "s1", "--background"])
    assert a.background is True
    assert parser().parse_args(["run", "s1"]).background is False
    assert DirectorOptions(out_root=".").input_path == "os"


def test_refused_outside_training_and_validation():
    r = Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER)
    with pytest.raises(ValueError):
        bgmod.BackgroundInput(r, client=object())


async def test_activate_never_activates_and_reengages_after_a_takeover(rs, monkeypatch, operator_dir):
    found = []

    class Win:
        window_id, pid, title = 7, 77, "Minecraft* 1.16.1 | RSG PRACTICE"

    def fake_find(*a, **k):
        found.append(1)
        return Win()

    import rsg.live.macos as macos

    monkeypatch.setattr(macos, "find_game_window", fake_find)
    monkeypatch.setattr(macos, "activate_game", lambda *a, **k: pytest.fail("background mode must never activate the game window"))
    async with FakePracticeServer(gates={"remote_input": None}) as srv:
        client = make_client(srv, *client_tokens(rs, Channel.INPUT_MOD))
        bg = bgmod.BackgroundInput(rs, client=client)
        r = bg.activate()
        assert isinstance(r, dict) and r["ok"] and r["window"]["id"] == 7 and found
        await bg.backend.start_input()
        try:
            srv.remote_input.suspend("operator_focus")  # the operator clicked into the game
            await asyncio.sleep(0.2)
            st = OperatorPause().read()
            assert st.paused and st.reason == "user_input" and bg.operator_takeovers == ["operator_focus"]
            r = bg.activate()
            assert isinstance(r, dict) and r.get("operator_paused")  # nothing happens while paused
            OperatorPause().clear(by="test")
            r = bg.activate()
            assert asyncio.iscoroutine(r)
            res = await r
            assert res["ok"] and bg.backend.engaged and bg.backend.fault is None and srv.remote_input.phase == "engaged"
        finally:
            await bg.backend.stop_input()


def test_refuses_to_start_next_to_a_live_os_input_session(rs, monkeypatch, operator_dir):
    import json
    import subprocess
    import sys
    import time

    import rsg.live.macos as macos
    from rsg.shell.operator_pause import SessionHeartbeat

    class Win:
        window_id, pid, title = 7, 77, "Minecraft* 1.16.1 | RSG PRACTICE"

    monkeypatch.setattr(macos, "find_game_window", lambda *a, **k: Win())
    bg = bgmod.BackgroundInput(rs, client=object())
    bg.started = True  # the director builds the body (body_factory) before it activates
    # no heartbeat, or our own process's: fine
    assert bgmod.other_os_input_session() is None
    SessionHeartbeat(what="self").beat(force=True)
    assert bg.activate()["ok"] is True
    # a live OS-input session of another process: refused
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        hb = SessionHeartbeat(what="live os")
        hb.beat(force=True)
        p = hb.path
        rec = json.loads(p.read_text())
        rec["pid"] = other.pid
        p.write_text(json.dumps(rec))
        r = bg.activate()
        assert r["ok"] is False and "OS input" in r["reason"]
        # a background (mod) session of another process, or a stale beat: no conflict
        rec["input_path"] = "mod"
        p.write_text(json.dumps(rec))
        assert bg.activate()["ok"] is True
        rec["input_path"] = "os"
        rec["t"] = time.time() - 60
        p.write_text(json.dumps(rec))
        assert bg.activate()["ok"] is True
    finally:
        other.kill()
        other.wait()


def test_training_mode_flags():
    a = parser().parse_args(["run", "s1", "--background", "--mode", "training"])
    assert a.mode == "training" and a.think_pause is None
    assert parser().parse_args(["run", "s1"]).mode == "validation"
    assert DirectorOptions(out_root=".").think_pause == "menu"
