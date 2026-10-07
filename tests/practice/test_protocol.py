"""Protocol constants, the privilege map, frames, seed redaction and error mapping."""

import json
import re
from pathlib import Path

import pytest

from rsg.core.errors import NotConfigured, Unavailable
from rsg.core.ruleset import Channel
from rsg.practice.errors import (
    NOT_ENABLED_CODES,
    PracticeBadRequest,
    PracticeConflict,
    PracticeDisconnected,
    PracticeNotEnabled,
    PracticeOracleError,
    PracticeTimeout,
    error_from_wire,
)
from rsg.practice.protocol import (
    OP_TABLE,
    SESSION_OPS,
    GateLevel,
    GateState,
    HelloInfo,
    OracleEvent,
    PushChannel,
    channel_for_op,
    channel_for_push,
    client_timeout_s,
    decode_frame,
    encode_request,
    finite_number,
    int_or_none,
    op_spec,
    redact_seed,
)

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL_MD = ROOT / "mods" / "rsg-practice" / "PROTOCOL.md"


def _protocol_ops() -> set[str]:
    text = PROTOCOL_MD.read_text(encoding="utf-8")
    section = text.split("## 6. Ops", 1)[1].split("### 6.1", 1)[0]
    return set(re.findall(r"^\| `([a-z_.]+)` \|", section, flags=re.M))


@pytest.mark.skipif(not PROTOCOL_MD.exists(), reason="mods/rsg-practice/PROTOCOL.md not present")
def test_op_table_covers_every_documented_op():
    documented = _protocol_ops()
    assert len(documented) >= 35
    assert documented <= set(OP_TABLE), sorted(documented - set(OP_TABLE))
    assert set(OP_TABLE) - documented == set(SESSION_OPS)


@pytest.mark.skipif(not PROTOCOL_MD.exists(), reason="mods/rsg-practice/PROTOCOL.md not present")
def test_gate_levels_match_protocol_table():
    text = PROTOCOL_MD.read_text(encoding="utf-8")
    section = text.split("## 6. Ops", 1)[1].split("### 6.1", 1)[0]
    for op, gate in re.findall(r"^\| `([a-z_.]+)` \| \w+ \| (READ|MUTATE|TICK) \|", section, flags=re.M):
        assert OP_TABLE[op].level.value == gate.lower(), op


def test_privilege_map():
    assert channel_for_op("state.player") is Channel.MINEFLAYER_STATE_FULL
    assert channel_for_op("structures.locate") is Channel.MINEFLAYER_STATE_FULL
    assert channel_for_op("scenario.status") is Channel.MINEFLAYER_STATE_FULL
    for op in ("world.command", "scenario.start", "scenario.stop", "scenario.reset", "kit.apply", "validate.run", "validate.mark", "validate.abort"):
        assert channel_for_op(op) is Channel.COMMANDS, op
        assert OP_TABLE[op].mutates
    for op in ("labels.configure", "labels.snapshot", "labels.status"):
        assert channel_for_op(op) is Channel.TEACHER_LABELS
    for op in ("tick.status", "tick.freeze", "tick.unfreeze", "tick.rate", "tick.step", "tick.step_observe"):
        assert channel_for_op(op) is Channel.SYNC_STEPPING
    # every MUTATE / TICK op needs more than plain state
    for spec in OP_TABLE.values():
        if spec.level in (GateLevel.MUTATE, GateLevel.TICK):
            assert spec.channel is not Channel.MINEFLAYER_STATE_FULL, spec.name


def test_unknown_ops_fail_closed():
    assert op_spec("tick.warp").channel is Channel.SYNC_STEPPING
    assert op_spec("labels.future").channel is Channel.TEACHER_LABELS
    assert op_spec("state.secret").channel is Channel.MINEFLAYER_STATE_FULL
    assert op_spec("world.explode").channel is Channel.COMMANDS
    assert op_spec("anything").channel is Channel.COMMANDS
    assert op_spec("anything").mutates


def test_push_channel_grants():
    assert channel_for_push("events") is Channel.MINEFLAYER_STATE_FULL
    assert channel_for_push("scenario") is Channel.MINEFLAYER_STATE_FULL
    assert channel_for_push("validate") is Channel.MINEFLAYER_STATE_FULL
    assert channel_for_push("labels") is Channel.TEACHER_LABELS
    assert channel_for_push("tick") is Channel.SYNC_STEPPING
    assert channel_for_push("mystery") is Channel.COMMANDS
    assert channel_for_push("input") is Channel.INPUT_MOD
    assert {c.value for c in PushChannel} == {"events", "labels", "tick", "scenario", "validate", "log", "input"}


def test_client_timeouts_exceed_the_mods():
    assert client_timeout_s("state.player", {}, 15.0) == 15.0
    assert client_timeout_s("scenario.start", {}, 15.0) > 120.0
    assert client_timeout_s("structures.locate", {}, 15.0) > 60.0
    assert client_timeout_s("tick.step", {"timeout_ms": 2000}, 15.0) == pytest.approx(12.0)
    assert client_timeout_s("validate.run", {"wait": True}, 15.0) > 4 * 3600
    assert client_timeout_s("validate.run", {"wait": False}, 15.0) == 30.0


def test_encode_decode_frames():
    line = encode_request("r1", "state.player", {"inventory": True})
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert json.loads(line) == {"id": "r1", "op": "state.player", "args": {"inventory": True}}
    with pytest.raises(ValueError):
        encode_request("r2", "ping", {"x": float("nan")})
    assert decode_frame(b'{"type":"push","ch":"events","seq":1,"msg":{}}\r\n')["type"] == "push"
    for bad in (b"[1,2]", b'{"no_type":1}', b"not json"):
        with pytest.raises(ValueError):
            decode_frame(bad)


def test_hello_info_and_gates():
    h = HelloInfo.model_validate({"session": "s3", "protocol": 1, "minecraft_version": "1.16.1", "gate": {"read": None, "mutate": "cheats_disabled", "tick": "tick_disabled"}, "future_field": 7})
    assert h.gate.refusal(GateLevel.READ) is None
    assert h.gate.refusal(GateLevel.MUTATE) == "cheats_disabled"
    assert h.gate.refusal(GateLevel.SESSION) is None
    assert h.gate.any_code("tick_disabled") and not h.gate.any_code("ruleset_run")
    assert GateState().refusal(GateLevel.TICK) is None


def test_oracle_event_model():
    msg = {"schema": "rsg-practice/event@1", "seq": 9123, "event": "damage", "side": "server", "server_tick": 4, "data": {"target": {"uuid": "u1", "is_player": True}, "health_lost": 3.0}, "new": 1}
    ev = OracleEvent.from_msg(msg)
    assert ev.event == "damage" and ev.seq == 9123 and ev.player_uuid == "u1"
    assert OracleEvent.from_msg({"seq": 1, "event": "death", "data": {"player": {"uuid": "u2", "name": "Dev"}}}).player_uuid == "u2"
    assert OracleEvent.from_msg({"seq": 2, "event": "chat", "data": {}}).player_uuid is None
    with pytest.raises(ValueError):
        OracleEvent.from_msg({"schema": "rsg-practice/labels@1", "seq": 1, "event": "x"})


def test_redact_seed_only_world_seeds():
    doc = {"run_id": "r", "world": {"seed": 123, "level_name": "p"}, "params": {"seed": 7}, "samples": [{"world": {"seed": 5}}]}
    out, n = redact_seed(doc)
    assert n == 2
    assert out["world"] == {"seed": None, "level_name": "p"}
    assert out["params"]["seed"] == 7  # an experiment's RNG seed is not the world seed
    assert out["samples"][0]["world"]["seed"] is None
    assert doc["world"]["seed"] == 123  # input untouched
    root, n2 = redact_seed({"seed": 99, "level_name": "x"}, root_is_world=True)
    assert root["seed"] is None and n2 == 1
    same, n3 = redact_seed({"world": {"seed": None}})
    assert n3 == 0 and same["world"]["seed"] is None


def test_number_helpers_keep_unknown_explicit():
    assert finite_number(1) == 1.0 and finite_number(float("inf")) is None and finite_number(True) is None and finite_number(None) is None
    assert int_or_none(3.0) == 3 and int_or_none(3.5) is None and int_or_none(False) is None and int_or_none("3") is None


def test_error_mapping():
    for code in NOT_ENABLED_CODES:
        e = error_from_wire(code, "m", op="tick.step")
        assert isinstance(e, PracticeNotEnabled) and isinstance(e, NotConfigured)
        assert e.code == code and e.op == "tick.step"
    assert isinstance(error_from_wire("conflict"), PracticeConflict)
    assert isinstance(error_from_wire("bad_request"), PracticeBadRequest)
    t = error_from_wire("timeout")
    assert isinstance(t, PracticeTimeout) and isinstance(t, TimeoutError) and isinstance(t, Unavailable)
    assert isinstance(error_from_wire("slow_consumer"), PracticeDisconnected)
    other = error_from_wire("internal", "boom", op="state.world")
    assert type(other) is PracticeOracleError and other.code == "internal" and "boom" in str(other)
    assert error_from_wire(None).code == "internal"
    msg = str(error_from_wire("dev_mode_off", op="state.world"))
    assert "dev_mode" in msg and "docs/PRACTICE_MOD.md" in msg
