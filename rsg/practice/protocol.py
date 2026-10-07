"""The rsg-practice oracle wire protocol, version 1 (``mods/rsg-practice/PROTOCOL.md``).

This module is the Python mirror of the protocol's constants and frame shapes, plus the
privilege map the client enforces before anything reaches the socket:

* every op and push channel is assigned the ``rsg.core.ruleset.Channel`` whose token a
  process must hold to use it (DESIGN.md section 6.7): unfiltered state, structures, the
  eye target, the dragon and the event stream need ``MINEFLAYER_STATE_FULL``; anything
  that changes the world (``world.command``, ``scenario.start/stop/reset``,
  ``kit.apply``, ``validate.run/mark/abort``) needs ``COMMANDS``; labels need
  ``TEACHER_LABELS``; tick control needs ``SYNC_STEPPING`` (TRAINING only); remote
  (background) input ``input.*`` and its ``input`` channel need ``INPUT_MOD`` (TRAINING /
  VALIDATION only);
* the world seed is passed through only with a ``SEED`` token (:func:`redact_seed`).

Unknown ops fall back to a prefix rule and finally to ``COMMANDS`` (fail closed: an op this
client does not know may change the world).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.ruleset import Channel

PROTOCOL_VERSION = 1
"""Oracle protocol major version (``ModInfo.PROTOCOL_VERSION``)."""

LOOPBACK_HOST = "127.0.0.1"
"""The mod binds IPv4 loopback only; the client never sends the token anywhere else."""

DEFAULT_PORT = 47615
"""``oracle.port`` default in ``config/rsg-practice.json``."""

MOD_ID = "rsg-practice"
ANNOUNCE_TAG = "RSG PRACTICE"
"""Text the mod appends to the F3 left column and the window title whenever it is loaded."""

HELLO_DEADLINE_S = 5.0
"""The mod closes a session whose hello did not complete within this many seconds."""

HELLO_MAX_BYTES = 8192
"""Maximum size of the (unauthenticated) hello line."""

DEFAULT_MOD_MAX_LINE_BYTES = 1 << 20
"""``oracle.max_line_bytes`` default: the longest request line the mod accepts."""

SCHEMA_EVENT = "rsg-practice/event@1"
SCHEMA_LABELS = "rsg-practice/labels@1"
SCHEMA_SCENARIO_RECORD = "rsg-practice/scenario-record@1"
SCHEMA_VALIDATION_RESULT = "rsg-practice/validation-result@1"
SCHEMA_MARKER = "rsg-practice/marker@1"
SCHEMA_WORLD_MARKER = "rsg-practice/world-marker@1"
SCHEMA_CONFIG = "rsg-practice/config@1"


class PushChannel(StrEnum):
    """Push channels a session can subscribe to (PROTOCOL.md section 3)."""

    EVENTS = "events"
    LABELS = "labels"
    TICK = "tick"
    SCENARIO = "scenario"
    VALIDATE = "validate"
    LOG = "log"
    INPUT = "input"


class GateLevel(StrEnum):
    """``SafetyGate.Level`` of an op; ``SESSION`` ops are handled by the transport itself."""

    SESSION = "session"
    READ = "read"
    MUTATE = "mutate"
    TICK = "tick"
    REMOTE_INPUT = "remote_input"
    FRAME_EXPORT = "frame_export"


SESSION_OPS: frozenset[str] = frozenset({"hello", "subscribe", "unsubscribe", "clock.sync", "bye"})


@dataclass(frozen=True)
class OpSpec:
    """One oracle op: its gate level, the capability channel it needs and a client timeout."""

    name: str
    level: GateLevel
    channel: Channel
    timeout_s: float | None = None  # client-side default; None -> PracticeClientConfig.request_timeout_s
    mutates: bool = False


_STATE = Channel.MINEFLAYER_STATE_FULL
_CMD = Channel.COMMANDS
_LBL = Channel.TEACHER_LABELS
_TICK = Channel.SYNC_STEPPING
_INPUT = Channel.INPUT_MOD
_FRAMES = Channel.FRAME_MOD

OP_TABLE: dict[str, OpSpec] = {
    s.name: s
    for s in (
        # session ops (transport)
        OpSpec("hello", GateLevel.SESSION, _STATE),
        OpSpec("subscribe", GateLevel.SESSION, _STATE),
        OpSpec("unsubscribe", GateLevel.SESSION, _STATE),
        OpSpec("clock.sync", GateLevel.SESSION, _STATE),
        OpSpec("bye", GateLevel.SESSION, _STATE),
        # oracle
        OpSpec("ping", GateLevel.READ, _STATE),
        OpSpec("status", GateLevel.READ, _STATE),
        OpSpec("ops.list", GateLevel.READ, _STATE),
        OpSpec("state.player", GateLevel.READ, _STATE),
        OpSpec("state.world", GateLevel.READ, _STATE),
        OpSpec("state.blocks", GateLevel.READ, _STATE),
        OpSpec("state.entities", GateLevel.READ, _STATE),
        OpSpec("state.structures", GateLevel.READ, _STATE),
        OpSpec("state.eye_target", GateLevel.READ, _STATE),
        OpSpec("state.dragon", GateLevel.READ, _STATE),
        OpSpec("state.snapshot", GateLevel.READ, _STATE),
        OpSpec("world.command", GateLevel.MUTATE, _CMD, mutates=True),
        # scenario (reads are state, changes are commands)
        OpSpec("scenario.list", GateLevel.READ, _STATE),
        OpSpec("scenario.start", GateLevel.MUTATE, _CMD, timeout_s=130.0, mutates=True),
        OpSpec("scenario.status", GateLevel.READ, _STATE),
        OpSpec("scenario.stop", GateLevel.MUTATE, _CMD, mutates=True),
        OpSpec("scenario.reset", GateLevel.MUTATE, _CMD, timeout_s=130.0, mutates=True),
        OpSpec("kit.list", GateLevel.READ, _STATE),
        OpSpec("kit.apply", GateLevel.MUTATE, _CMD, mutates=True),
        OpSpec("structures.locate", GateLevel.READ, _STATE, timeout_s=70.0),
        # labels
        OpSpec("labels.configure", GateLevel.READ, _LBL),
        OpSpec("labels.snapshot", GateLevel.READ, _LBL, timeout_s=15.0),
        OpSpec("labels.status", GateLevel.READ, _LBL),
        # tick control (TRAINING only)
        OpSpec("tick.status", GateLevel.READ, _TICK),
        OpSpec("tick.freeze", GateLevel.TICK, _TICK, mutates=True),
        OpSpec("tick.unfreeze", GateLevel.TICK, _TICK, mutates=True),
        OpSpec("tick.rate", GateLevel.TICK, _TICK, mutates=True),
        OpSpec("tick.step", GateLevel.TICK, _TICK, timeout_s=70.0, mutates=True),
        OpSpec("tick.step_observe", GateLevel.TICK, _TICK, timeout_s=70.0, mutates=True),
        # validation experiments
        OpSpec("validate.list", GateLevel.READ, _STATE),
        OpSpec("validate.run", GateLevel.MUTATE, _CMD, timeout_s=30.0, mutates=True),
        OpSpec("validate.status", GateLevel.READ, _STATE),
        OpSpec("validate.mark", GateLevel.MUTATE, _CMD, mutates=True),
        OpSpec("validate.abort", GateLevel.MUTATE, _CMD, mutates=True),
        OpSpec("validate.results", GateLevel.READ, _STATE),
        # remote (background) input: TRAINING / VALIDATION only (PROTOCOL.md section 14)
        OpSpec("input.engage", GateLevel.REMOTE_INPUT, _INPUT, mutates=True),
        OpSpec("input.events", GateLevel.REMOTE_INPUT, _INPUT, mutates=True),
        OpSpec("input.heartbeat", GateLevel.READ, _INPUT, mutates=True),
        OpSpec("input.release_all", GateLevel.READ, _INPUT, mutates=True),
        OpSpec("input.disengage", GateLevel.READ, _INPUT, mutates=True),
        OpSpec("input.status", GateLevel.READ, _INPUT),
        # frame export (the frames themselves travel on the frame socket, PROTOCOL.md section 15)
        OpSpec("frame.status", GateLevel.READ, _FRAMES),
        # client control: save the world and quit the game (needs allow_client_quit in the mod config)
        OpSpec("client.quit", GateLevel.READ, _CMD, timeout_s=10.0, mutates=True),
    )
}
"""Every op of PROTOCOL.md section 6 plus the session ops of section 3."""

_PREFIX_CHANNELS: tuple[tuple[str, Channel], ...] = (
    ("tick.", _TICK),
    ("input.", _INPUT),
    ("frame.", _FRAMES),
    ("labels.", _LBL),
    ("state.", _STATE),
)

CHANNEL_GRANTS: dict[PushChannel, Channel] = {
    PushChannel.EVENTS: _STATE,
    PushChannel.SCENARIO: _STATE,
    PushChannel.VALIDATE: _STATE,
    PushChannel.LOG: _STATE,
    PushChannel.LABELS: _LBL,
    PushChannel.TICK: _TICK,
    PushChannel.INPUT: _INPUT,
}
"""The capability channel a subscription to each push channel needs."""

VALIDATE_WAIT_TIMEOUT_S = 4 * 3600.0 + 60.0
"""Client timeout for ``validate.run`` with ``wait: true`` (the mod allows 4 h)."""

TICK_TIMEOUT_SLACK_S = 10.0
"""Added to a step request's own ``timeout_ms`` for the client-side timeout."""


def op_spec(op: str) -> OpSpec:
    """The spec of ``op``; unknown ops get a fail-closed spec (prefix rule, else COMMANDS)."""
    spec = OP_TABLE.get(op)
    if spec is not None:
        return spec
    for prefix, ch in _PREFIX_CHANNELS:
        if op.startswith(prefix):
            return OpSpec(op, GateLevel.MUTATE, ch, mutates=True)
    return OpSpec(op, GateLevel.MUTATE, _CMD, mutates=True)


def channel_for_op(op: str) -> Channel:
    return op_spec(op).channel


def channel_for_push(channel: str) -> Channel:
    """The capability needed to subscribe to push ``channel`` (unknown channels: COMMANDS, fail closed)."""
    try:
        return CHANNEL_GRANTS[PushChannel(channel)]
    except ValueError:
        return _CMD


def client_timeout_s(op: str, args: Mapping[str, Any], default_s: float) -> float:
    """Client-side timeout for one request: longer than the mod's own, so the mod answers first."""
    if op in ("tick.step", "tick.step_observe"):
        ms = args.get("timeout_ms")
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
            return float(ms) / 1000.0 + TICK_TIMEOUT_SLACK_S
    if op == "validate.run" and bool(args.get("wait", False)):
        return VALIDATE_WAIT_TIMEOUT_S
    spec = OP_TABLE.get(op)
    if spec is not None and spec.timeout_s is not None:
        return max(spec.timeout_s, default_s)
    return default_s


# --- frames ---------------------------------------------------------------------------------------------


def encode_request(request_id: str, op: str, args: Mapping[str, Any] | None) -> bytes:
    """One NDJSON request line (UTF-8, ``\\n``-terminated). NaN/inf are refused (not JSON)."""
    payload = {"id": request_id, "op": op, "args": dict(args or {})}
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return (text + "\n").encode("utf-8")


def decode_frame(line: bytes | str) -> dict[str, Any]:
    """Parse one line from the mod; raises ``ValueError`` unless it is a JSON object with a ``type``."""
    text = line.decode("utf-8") if isinstance(line, (bytes, bytearray)) else line
    text = text.rstrip("\r\n")
    obj = json.loads(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        raise ValueError("frame is not a JSON object with a string 'type'")
    return obj


class GateState(BaseModel):
    """Current refusal code per gate level (``None`` = allowed)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    read: str | None = None
    mutate: str | None = None
    tick: str | None = None
    remote_input: str | None = None
    frame_export: str | None = None

    def refusal(self, level: GateLevel) -> str | None:
        if level is GateLevel.SESSION:
            return None
        return getattr(self, level.value)

    def any_code(self, code: str) -> bool:
        return code in (self.read, self.mutate, self.tick, self.remote_input, self.frame_export)


class HelloInfo(BaseModel):
    """The successful ``hello`` result (PROTOCOL.md section 2)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    session: str
    protocol: int
    mod_version: str | None = None
    minecraft_version: str | None = None
    dev_mode: bool | None = None
    world_loaded: bool | None = None
    gate: GateState = Field(default_factory=GateState)
    channels: tuple[str, ...] = ()
    ops: tuple[str, ...] = ()
    session_ops: tuple[str, ...] = ()
    server_wall_ms: int | None = None
    server_mono_ns: int | None = None


class PushFrame(BaseModel):
    """One ``push`` frame: ``seq`` counts per session and channel from 1."""

    model_config = ConfigDict(frozen=True)

    ch: str
    seq: int
    msg: dict[str, Any]


class OracleEvent(BaseModel):
    """One ``rsg-practice/event@1`` message from the ``events`` channel (PROTOCOL.md section 7).

    ``seq`` is the mod-global event sequence: gaps mean events filtered out for this
    session, never lost events. ``data`` keeps the event's payload as sent.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    schema_id: str = Field(default=SCHEMA_EVENT, alias="schema")
    seq: int
    event: str
    side: str | None = None
    wall_ms: int | None = None
    mono_ns: int | None = None
    server_tick: int | None = None
    world_time: int | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_msg(cls, msg: Mapping[str, Any]) -> "OracleEvent":
        if msg.get("schema") not in (None, SCHEMA_EVENT):
            raise ValueError(f"not a {SCHEMA_EVENT} message (schema={msg.get('schema')!r})")
        return cls.model_validate(dict(msg))

    @property
    def player_uuid(self) -> str | None:
        p = self.data.get("player")
        if isinstance(p, Mapping) and isinstance(p.get("uuid"), str):
            return p["uuid"]
        t = self.data.get("target")
        if isinstance(t, Mapping) and t.get("is_player") and isinstance(t.get("uuid"), str):
            return t["uuid"]
        return None


class CommandResult(BaseModel):
    """``world.command`` result: the command's int result and its feedback lines (en_us)."""

    model_config = ConfigDict(frozen=True)

    command: str
    result: int | None = None
    feedback: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return "\n".join(self.feedback)


class ClockReading(BaseModel):
    """One ``clock.sync`` round trip (PROTOCOL.md section 3)."""

    model_config = ConfigDict(frozen=True)

    t0_ns: int
    t1_ns: int
    remote_mono_ns: int
    remote_wall_ms: int | None = None
    frame: int | None = None
    server_tick: int | None = None

    @property
    def rtt_ns(self) -> int:
        return self.t1_ns - self.t0_ns

    @property
    def offset_ns(self) -> float:
        """Mod ``mono_ns`` minus the local clock, assuming a symmetric path."""
        return self.remote_mono_ns - (self.t0_ns + self.t1_ns) / 2.0


# --- seed redaction -------------------------------------------------------------------------------------


def redact_seed(obj: Any, *, root_is_world: bool = False) -> tuple[Any, int]:
    """Copy of ``obj`` with every world seed replaced by ``None``; also returns how many were redacted.

    A world seed is the ``seed`` key of a ``world`` object (scenario records, validation
    results, ``state.snapshot``) or, with ``root_is_world``, of ``obj`` itself
    (``state.world``). Other ``seed`` keys (an experiment's RNG seed parameter) are kept.
    """
    count = 0

    def walk(v: Any, is_world: bool) -> Any:
        nonlocal count
        if isinstance(v, Mapping):
            out: dict[str, Any] = {}
            for k, sub in v.items():
                if is_world and k == "seed":
                    if sub is not None:
                        count += 1
                    out[k] = None
                else:
                    out[k] = walk(sub, k == "world")
            return out
        if isinstance(v, list):
            return [walk(x, False) for x in v]
        return v

    return walk(obj, root_is_world), count


SEED_TEXT_RE = re.compile(r"(Seed: \[)(-?\d+)(\])")
"""The vanilla ``/seed`` feedback (``commands.seed.success``, en_us): ``Seed: [<long>]``."""

SEED_TEXT_MARKER = "Seed: ["
REDACTED_SEED_TEXT = "<redacted>"


def redact_seed_text(obj: Any) -> tuple[Any, int]:
    """Copy of ``obj`` with the seed in every ``Seed: [<n>]`` string replaced; also returns the count.

    Defence in depth for text that carries the vanilla ``/seed`` output (``world.command``
    feedback, ``chat`` events, log lines) when the client holds no ``SEED`` token. Objects
    without the marker text are returned unchanged (no copy).
    """
    count = 0

    def walk(v: Any) -> Any:
        nonlocal count
        if isinstance(v, str):
            if SEED_TEXT_MARKER not in v:
                return v
            out, n = SEED_TEXT_RE.subn(lambda m: f"{m.group(1)}{REDACTED_SEED_TEXT}{m.group(3)}", v)
            count += n
            return out
        if isinstance(v, Mapping):
            return {k: walk(sub) for k, sub in v.items()}
        if isinstance(v, (list, tuple)):
            return type(v)(walk(x) for x in v)
        return v

    out = walk(obj)
    return (out, count) if count else (obj, 0)


def finite_number(v: Any) -> float | None:
    """``v`` as a finite float, else ``None`` (unknown is explicit, never 0)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def int_or_none(v: Any) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and not v.is_integer():
        return None
    return int(v)
