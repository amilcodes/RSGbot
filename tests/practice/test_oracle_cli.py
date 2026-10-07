"""``python -m rsg.practice.oracle_cli``: op gating, the commands against the fake oracle, wait and logging."""

import json

import pytest

from rsg.core.ruleset import install_ruleset
from rsg.practice import oracle_cli as oc
from rsg.practice.testing import FakePracticeServer, client_tokens, make_client, practice_rulesets


def test_check_op_gates():
    oc.check_op("state.player", mutate=False, allow_input=False, operator_paused=True)  # reads always pass
    with pytest.raises(oc.Refused, match="--mutate"):
        oc.check_op("tick.freeze", mutate=False, allow_input=False, operator_paused=False)
    oc.check_op("tick.freeze", mutate=True, allow_input=False, operator_paused=False)
    with pytest.raises(oc.Refused, match="operator pause"):
        oc.check_op("world.command", mutate=True, allow_input=False, operator_paused=True)
    with pytest.raises(oc.Refused, match="--input"):
        oc.check_op("input.events", mutate=True, allow_input=False, operator_paused=False)
    with pytest.raises(oc.Refused, match="operator pause"):
        oc.check_op("input.events", mutate=True, allow_input=True, operator_paused=True)
    for safe in ("input.release_all", "input.disengage"):
        oc.check_op(safe, mutate=False, allow_input=False, operator_paused=True)


def _args(*argv):
    return oc.parser().parse_args(list(argv))


async def test_commands_against_the_fake_oracle():
    rs = practice_rulesets()["validation"]
    install_ruleset(rs)
    async with FakePracticeServer() as srv:
        def client():
            return make_client(srv, *client_tokens(rs, oc.Channel.COMMANDS))

        out = await oc.run(_args("hello"), client(), lambda: False)
        assert out["hello"]["minecraft_version"] == "1.16.1" and out["missing_ops"] == []
        assert "token" not in json.dumps(out).lower()
        out = await oc.run(_args("player", "--no-inv"), client(), lambda: False)
        assert out["player"]["pos"]
        out = await oc.run(_args("cmd", "/time set day"), client(), lambda: False)
        assert out["command"] == "/time set day" and srv.commands[-1] == "/time set day"
        with pytest.raises(oc.Refused):
            await oc.run(_args("cmd", "/time set night"), client(), lambda: True)
        assert srv.commands[-1] == "/time set day"  # nothing sent while paused
        with pytest.raises(oc.Refused):
            await oc.run(_args("call", "scenario.stop"), client(), lambda: False)
        out = await oc.run(_args("call", "scenario.list"), client(), lambda: False)
        assert out["op"] == "scenario.list"


class _StubClient:
    def __init__(self, frozen=True, fail=0):
        self.calls = []
        self.frozen = frozen
        self.fail = fail

    async def connect(self):
        if self.fail:
            self.fail -= 1
            raise OSError("connection refused")

        class H:
            world_loaded = True
            ops = tuple(n for n in oc.OP_TABLE)

            def model_dump(self, mode="json"):
                return {"world_loaded": True}

        return H()

    async def call(self, op, args=None):
        self.calls.append(op)
        if op == "tick.status":
            return {"frozen": self.frozen}
        if op == "tick.unfreeze":
            self.frozen = False
            return {"frozen": False}
        return {}

    async def status(self):
        return {"screen": None}

    async def state_player(self, inventory=True):
        return {"pos": [0, 64, 0]}

    async def close(self):
        pass


def test_stopcheck_unfreezes_only_when_not_paused(capsys):
    c = _StubClient()
    assert oc.main(["stopcheck", "--unfreeze"], client_factory=lambda a, e: c, paused=lambda: True) == oc.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["frozen"] is True and "not sent" in out["unfreeze"] and "tick.unfreeze" not in c.calls
    assert oc.main(["stopcheck", "--unfreeze"], client_factory=lambda a, e: c, paused=lambda: False) == oc.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["tick_after"] == {"frozen": False} and "tick.unfreeze" in c.calls


def test_wait_retries_until_connected(capsys):
    c = _StubClient(fail=2)
    slept = []
    assert oc.main(["wait", "--timeout", "60", "--interval", "0.5"], client_factory=lambda a, e: c, paused=lambda: False, sleep=slept.append) == oc.EXIT_OK
    assert slept == [0.5, 0.5] and json.loads(capsys.readouterr().out)["ok"] is True


def test_unreachable_is_unavailable_and_mutations_are_logged(tmp_path, capsys):
    log = tmp_path / "operator_log.md"
    rc = oc.main(["call", "tick.freeze", "--mutate", "--operator-log", str(log)], client_factory=lambda a, e: _StubClient(fail=1), paused=lambda: False)
    assert rc == oc.EXIT_UNAVAILABLE
    assert "[oracle] tick.freeze" in log.read_text()
    rc = oc.main(["call", "input.events", "--operator-log", str(log)], client_factory=lambda a, e: _StubClient(), paused=lambda: False)
    assert rc == oc.EXIT_REFUSED and "--input" in log.read_text().splitlines()[-1]
    capsys.readouterr()
    assert oc.main(["player", "--operator-log", str(log)], client_factory=lambda a, e: _StubClient(), paused=lambda: False) == oc.EXIT_OK
    assert len(log.read_text().splitlines()) == 2  # reads are not logged


def test_not_configured_without_a_token(tmp_path, capsys):
    rc = oc.main(["hello", "--game-dir", str(tmp_path), "--mode", "validation"], env={})
    assert rc == oc.EXIT_NOT_CONFIGURED
    assert "RSG_PRACTICE_TOKEN" in capsys.readouterr().out


def test_named_instance_ignores_a_process_wide_port(tmp_path, monkeypatch):
    """`oracle_cli --game-dir/--instance X` dials X's own oracle port even when RSG_PRACTICE_PORT
    points at another instance (both instances share one token: the wrong port drives the wrong game)."""
    from rsg.practice import instances as pi

    gd = tmp_path / "minecraft-rsg-practice-2"
    (gd / "config").mkdir(parents=True)
    (gd / "config" / "rsg-practice.json").write_text(json.dumps({"dev_mode": True, "oracle": {"enabled": True, "port": 47625, "token": "a" * 64}, "frame_export": {"enabled": True, "port": 47626}}))
    env = {"RSG_PRACTICE_PORT": "47615"}
    assert oc.make_client(_args("hello", "--game-dir", str(gd)), env).config.port == 47625
    monkeypatch.setattr(pi, "APP_SUPPORT", tmp_path)
    assert oc.make_client(_args("hello", "--instance", "2"), env).config.port == 47625
    assert oc.make_client(_args("hello", "--instance", "2", "--port", "47999"), env).config.port == 47999  # explicit --port still wins
