"""``python -m rsg.practice``: sentinel, detect delegation and the doctor."""

import json
import socket

from rsg.core.ruleset import install_ruleset
from rsg.practice.__main__ import EXIT_NOT_CONFIGURED, EXIT_OK, EXIT_USAGE, main, run_doctor
from rsg.practice.detect import EXIT_PRACTICE_FOUND
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets


def test_sentinel_create_and_remove(tmp_path, capsys):
    assert main(["sentinel", "create", "--game-dir", str(tmp_path), "--run-id", "r1"]) == EXIT_OK
    lock = tmp_path / "rsg-ruleset-run.lock"
    assert json.loads(lock.read_text())["run_id"] == "r1"
    assert main(["sentinel", "create", "--game-dir", str(tmp_path), "--run-id", "r2"]) == EXIT_USAGE
    assert main(["sentinel", "remove", "--game-dir", str(tmp_path), "--run-id", "r2"]) == EXIT_USAGE  # not its lock
    assert lock.exists()
    assert main(["sentinel", "remove", "--game-dir", str(tmp_path), "--run-id", "r1"]) == EXIT_OK
    assert not lock.exists()
    assert main(["sentinel", "remove", "--game-dir", str(tmp_path), "--run-id", "r1"]) == EXIT_OK


def test_usage_and_detect_delegation(tmp_path):
    assert main([]) == EXIT_USAGE
    assert main(["bogus"]) == EXIT_USAGE
    (tmp_path / "rsg-practice.marker.json").write_text("{}")
    assert main(["detect", "--game-dir", str(tmp_path)]) == EXIT_PRACTICE_FOUND


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_doctor_without_a_game_is_not_configured(capsys):
    port = _free_port()
    assert main(["doctor", "--port", str(port)], env={"RSG_PRACTICE_TOKEN": "a" * 64}) == EXIT_NOT_CONFIGURED
    assert "not configured" in capsys.readouterr().err


def test_doctor_without_a_token_is_not_configured(capsys):
    assert main(["doctor", "--mode", "teacher"], env={}) == EXIT_NOT_CONFIGURED
    assert "RSG_PRACTICE_TOKEN" in capsys.readouterr().err


async def test_run_doctor_report():
    rs = practice_rulesets()["validation"]
    install_ruleset(rs)
    async with FakePracticeServer() as srv:
        srv.handlers.pop("validate.abort")  # pretend this build lacks one op
        c = make_client(srv, *client_tokens(rs))
        report = await run_doctor(c)
        assert report["minecraft_version"] == "1.16.1" and report["protocol"] == 1
        assert report["gates"]["tick"] == "tick_disabled"
        assert report["missing_ops"] == ["validate.abort"] and report["extra_ops"] == []
        assert report["status"]["mod_version"] == "0.1.0-fake"
        assert not c.connected
