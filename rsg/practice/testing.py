"""Test doubles for the practice client (offline tests only; never used against a real game).

    FakePracticeServer   an in-process asyncio TCP server speaking oracle protocol 1 over
                         real loopback sockets: hello/auth with the 5 s deadline, busy,
                         oversize lines, pipelining with out-of-order replies, subscribe
                         filters, per-channel push sequence numbers, progress frames,
                         clock.sync, bye, per-level gates, and scripted scenario, validation
                         and tick engines that mirror the mod's documented semantics
    FakeWorld            the state the fake answers ``state.*`` with (PROTOCOL.md 6.1 shapes)
    FakeOpError          raise from a custom handler to answer with an error code
    practice_rulesets    VALIDATION / TEACHER / TRAINING rulesets and their client tokens
    make_client          a PracticeOracleClient pointed at a FakePracticeServer

The fake implements what PROTOCOL.md specifies, nothing more: tests built on it check the
client against the documented contract, never against a live mod. Behaviour the mod has
but the fake lacks (real state, structure search, lockstep rendering) stays untested.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

from rsg.core.ruleset import CapabilityToken, Channel, ProcessRole, Ruleset, RunMode

from .config import PracticeClientConfig
from .protocol import (
    HELLO_MAX_BYTES,
    OP_TABLE,
    PROTOCOL_VERSION,
    SCHEMA_EVENT,
    SCHEMA_LABELS,
    SCHEMA_SCENARIO_RECORD,
    SCHEMA_VALIDATION_RESULT,
    GateLevel,
    PushChannel,
)


class FakeOpError(Exception):
    """Raised by a fake handler: the request is answered with ``ok: false`` and this code."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message or code


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_player() -> dict[str, Any]:
    return {
        "name": "Dev", "uuid": "00000000-0000-0000-0000-00000000d0e5", "dimension": "minecraft:overworld",
        "pos": [12.5, 64.0, -3.2], "eye_pos": [12.5, 65.62, -3.2], "velocity": [0.0, -0.0784, 0.0],
        "yaw": 47.3, "pitch": 12.0, "on_ground": True, "sneaking": False, "sprinting": False, "swimming": False,
        "in_lava": False, "in_water": False, "on_fire": False, "fire_ticks": 0, "fall_distance": 0.0, "air": 300,
        "health": 20.0, "max_health": 20.0, "absorption": 0.0, "food": 20, "saturation": 5.0, "exhaustion": 0.0,
        "armor": 2, "armor_toughness": 0.0, "xp_level": 0, "effects": [], "selected_slot": 0, "gamemode": "survival",
        "sleeping": False, "blocking": False, "using_item": None, "attack_cooldown": 1.0,
        "spawn_point": {"pos": [10, 64, -2], "dimension": "minecraft:overworld", "forced": False},
        "screen": None,
        "inventory": [{"slot": 0, "item": "minecraft:stone_axe", "count": 1, "damage": 3, "max_damage": 131, "nbt": None}],
        "armor_slots": {"head": None, "chest": None, "legs": None, "feet": {"item": "minecraft:golden_boots", "count": 1, "damage": 0, "max_damage": 91, "nbt": None}},
        "offhand": {"item": "minecraft:shield", "count": 1, "damage": 0, "max_damage": 336, "nbt": None},
        "cursor": None, "igt_ticks": 5600,
    }


def default_world() -> dict[str, Any]:
    return {
        "server_tick": 1234, "world_time": 5678, "day_time": 5678, "igt_ticks": 5600,
        "difficulty": "easy", "difficulty_locked": False, "cheats_allowed": True, "hardcore": False,
        "weather": {"raining": False, "thundering": False}, "seed": 123456789, "level_name": "practice",
        "dedicated": False, "paused": False, "loaded_dimensions": ["minecraft:overworld", "minecraft:the_nether"],
        "game_rules": {"doDaylightCycle": True, "doMobSpawning": True, "keepInventory": False},
    }


def default_structures() -> list[dict[str, Any]]:
    return [
        {"kind": "bastion_remnant", "dimension": "minecraft:the_nether", "chunk": [12, -7], "start_pos": [192, 0, -112],
         "bounds": [176, 30, -130, 240, 90, -60], "bastion_type": "bridge",
         "start_template": "minecraft:bastion/bridge/starting_pieces/entrance_base", "starter_staircase_chunk": None,
         "portal_room": None, "distance": 245.3},
        {"kind": "fortress", "dimension": "minecraft:the_nether", "chunk": [-20, 5], "start_pos": [-320, 64, 80],
         "bounds": [-360, 48, 40, -280, 90, 140], "bastion_type": None, "start_template": None,
         "starter_staircase_chunk": None, "portal_room": None, "distance": 330.0},
        {"kind": "stronghold", "dimension": "minecraft:overworld", "chunk": [88, -53], "start_pos": [1412, 30, -844],
         "bounds": [1380, 10, -880, 1450, 50, -800], "bastion_type": None, "start_template": None,
         "starter_staircase_chunk": [88, -53], "portal_room": [1400, 20, -870, 1410, 28, -860], "distance": 1536.2},
    ]


def default_scenarios() -> list[dict[str, Any]]:
    return [
        {"id": "fortress.blaze_bunker", "phase": "fortress", "title": "Spawner bunker", "procedure": "fortress_spawner",
         "dimension": "minecraft:the_nether", "kit": "fortress", "variants": 4, "set_piece": True,
         "fact_ids": ["V03", "V04", "V17"], "params": {"approach_distance": 24}, "implemented": True, "time_limit_s": 600},
        {"id": "portal.lava_pool_cast", "phase": "portal", "title": "Bucket portal", "procedure": "lava_pool",
         "dimension": "minecraft:overworld", "kit": "portal_cast", "variants": 3, "set_piece": True,
         "fact_ids": ["V01"], "params": {"generate": False}, "implemented": True, "time_limit_s": 240},
        {"id": "end.dragon_perch", "phase": "dragon", "title": "Sitting dragon", "procedure": "end_fight",
         "dimension": "minecraft:the_end", "kit": "dragon", "variants": 1, "set_piece": True,
         "fact_ids": ["V05", "V06"], "params": {}, "implemented": True, "time_limit_s": 600},
    ]


def default_experiments() -> list[dict[str, Any]]:
    return [
        {"id": "v14_boat_fall", "validation_id": "V14", "mode": "automatic", "operator": "none", "scenario": None,
         "procedure": "boat_fall", "fact_ids": ["boat.fall_immunity_exceptions"], "params": {"height_min": 5, "height_max": 60}, "sample_size": 56, "implemented": True},
        {"id": "v01_bucket_portal", "validation_id": "V01", "mode": "semi_automatic", "operator": "agent", "scenario": "portal.lava_pool_cast",
         "procedure": "portal_cast_observer", "fact_ids": ["portal.bucket_cast_order", "fluid.mixing"], "params": {}, "sample_size": 50, "implemented": True},
        {"id": "v18_water_trap", "validation_id": "V18", "mode": "observe_only", "operator": "human", "scenario": None,
         "procedure": None, "fact_ids": ["dragon.water_trap_works"], "params": {}, "sample_size": 3, "implemented": False},
    ]


@dataclass
class FakeWorld:
    """Mutable ground truth answered by the fake's ``state.*`` handlers."""

    player: dict[str, Any] | None = field(default_factory=default_player)
    world: dict[str, Any] | None = field(default_factory=default_world)
    entities: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    structures: list[dict[str, Any]] = field(default_factory=default_structures)
    eye_target: dict[str, Any] = field(
        default_factory=lambda: {"from": [100.5, 70.0, 20.5], "target": [1416, 0, -840], "target_chunk": [88, -53], "chunk_offset": [8, 8],
                                 "horizontal_distance": 1536.2, "sinks": False, "stronghold_found": True,
                                 "method": "ChunkGenerator#locateStructure(STRONGHOLD, 100, false)"}
    )
    dragon: dict[str, Any] = field(
        default_factory=lambda: {"end_loaded": False, "dragon_alive": None, "uuid": None, "phase": None, "health": None, "max_health": None,
                                 "pos": None, "head_pos": None, "head_aabb": None, "crystals_alive": None, "crystals": [],
                                 "fight": {"dragon_killed": None, "previously_killed": None, "exit_portal": None}, "perch_target": None}
    )


@dataclass
class FakeSession:
    id: str
    writer: asyncio.StreamWriter
    authenticated: bool = False
    role: str | None = None
    client: str | None = None
    channels: set[str] = field(default_factory=set)
    filters: dict[str, set[str]] = field(default_factory=dict)
    seq: dict[str, int] = field(default_factory=dict)
    closed: bool = False

    def send(self, obj: Mapping[str, Any] | str) -> None:
        if self.closed or self.writer.is_closing():
            return
        line = obj if isinstance(obj, str) else json.dumps(obj, separators=(",", ":"))
        self.writer.write(line.encode("utf-8") + b"\n")


@dataclass
class FakeOpContext:
    server: "FakePracticeServer"
    session: FakeSession
    request_id: Any
    op: str

    def progress(self, message: Mapping[str, Any]) -> None:
        body = {"type": "progress", "id": self.request_id}
        body.update({k: v for k, v in message.items() if k not in ("type", "id")})
        self.session.send(body)


Handler = Callable[[FakeOpContext, dict[str, Any]], Any | Awaitable[Any]]

_TICK_MIN_TPS = 0.5
_TICK_MAX_TPS = 200.0


class FakePracticeServer:
    """In-process NDJSON oracle on 127.0.0.1 (random port). Use ``async with`` or start/stop."""

    def __init__(
        self,
        *,
        token: str | None = None,
        protocol: int = PROTOCOL_VERSION,
        minecraft_version: str = "1.16.1",
        mod_version: str = "0.1.0-fake",
        max_clients: int = 4,
        max_line_bytes: int = 1 << 20,
        hello_timeout_s: float = 5.0,
        world: FakeWorld | None = None,
        gates: Mapping[str, str | None] | None = None,
        scenarios: Sequence[Mapping[str, Any]] | None = None,
        experiments: Sequence[Mapping[str, Any]] | None = None,
        result_dir: Path | None = None,
        auto_finish_experiments: bool = True,
        experiment_samples: int = 3,
        tick_max_step: int = 1200,
    ) -> None:
        self.token = token or secrets.token_hex(32)
        self.protocol = protocol
        self.minecraft_version = minecraft_version
        self.mod_version = mod_version
        self.max_clients = max_clients
        self.max_line_bytes = max_line_bytes
        self.hello_timeout_s = hello_timeout_s
        self.world = world or FakeWorld()
        self.gates: dict[str, str | None] = {"read": None, "mutate": None, "tick": "tick_disabled", "remote_input": "remote_input_disabled", "frame_export": "frame_export_disabled"}
        self.gates.update(dict(gates or {}))
        self.scenarios = [dict(s) for s in (scenarios if scenarios is not None else default_scenarios())]
        self.experiments = [dict(e) for e in (experiments if experiments is not None else default_experiments())]
        self.result_dir = result_dir
        self.auto_finish_experiments = auto_finish_experiments
        self.experiment_samples = experiment_samples
        self.handlers: dict[str, Handler] = {}
        self.sessions: list[FakeSession] = []
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.hellos: list[dict[str, Any]] = []
        self.commands: list[str] = []
        self.command_args: list[dict[str, Any]] = []
        self.marks: list[tuple[str, Any]] = []
        self.label_settings: dict[str, Any] = {"every_n_frames": 1, "categories": ["entity", "lava"], "sink": "stream"}
        self.event_seq = itertools.count(9000)
        self.session_ids = itertools.count(1)
        self.response_delays: dict[str, float] = {}
        # scenario engine
        self.active_scenario: dict[str, Any] | None = None
        self.last_scenario: dict[str, Any] | None = None
        # validation engine
        self.active_experiment: dict[str, Any] | None = None
        self.results: list[dict[str, Any]] = []
        # tick engine
        self.tick: dict[str, Any] = {"frozen": False, "tps": 20.0, "server_tick": 1234, "client_tick": 1230, "frame": 50_000, "max_step": tick_max_step}
        self._server: asyncio.base_events.Server | None = None
        self._conn_tasks: set[asyncio.Task[Any]] = set()
        self._bg: set[asyncio.Task[Any]] = set()
        # remote input engine (PROTOCOL.md section 14)
        self.remote_input = FakeRemoteInput(self)
        self._install_default_handlers()
        self.remote_input.install(self.handlers)

    # -- lifecycle -------------------------------------------------------------------------------------------
    @property
    def port(self) -> int:
        assert self._server is not None, "server not started"
        return int(self._server.sockets[0].getsockname()[1])

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._on_connect, "127.0.0.1", 0, limit=self.max_line_bytes)
        return self.port

    async def stop(self) -> None:
        for t in list(self._bg):
            t.cancel()
        await asyncio.gather(*self._bg, return_exceptions=True)
        for s in list(self.sessions):
            self._close_session(s)
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for t in list(self._conn_tasks):
            t.cancel()
        await asyncio.gather(*self._conn_tasks, return_exceptions=True)

    async def __aenter__(self) -> "FakePracticeServer":
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    def env(self) -> dict[str, str]:
        """Environment for a client of this server (token only)."""
        return {"RSG_PRACTICE_TOKEN": self.token}

    def client_config(self, **overrides: Any) -> PracticeClientConfig:
        return PracticeClientConfig(port=self.port, **overrides)

    def _spawn(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        t = asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    def _close_session(self, s: FakeSession) -> None:
        if not s.closed and getattr(self, "remote_input", None) is not None:
            self.remote_input.on_session_closed(s.id)
        s.closed = True
        try:
            s.writer.close()
        except Exception:  # noqa: BLE001
            pass

    async def drop_all(self) -> None:
        """Close every connection abruptly (no error frame), as if the game crashed."""
        for s in list(self.sessions):
            self._close_session(s)
        await asyncio.sleep(0)

    def fail_session(self, code: str, message: str = "") -> None:
        """Send a session-level error frame to every session and close them (e.g. ``slow_consumer``)."""
        for s in list(self.sessions):
            s.send({"type": "error", "code": code, "message": message or code})
            self._close_session(s)

    def ruleset_sentinel(self, message: str = "ruleset sentinel appeared") -> None:
        """Model the oracle watchdog seeing ``rsg-ruleset-run.lock``: every gate refuses with
        ``ruleset_run`` and every session gets the fatal ``ruleset_run`` error frame and is closed."""
        self.gates.update({"read": "ruleset_run", "mutate": "ruleset_run", "tick": "ruleset_run"})  # remote_input: refused through read
        self.fail_session("ruleset_run", message)

    def send_raw(self, line: str, *, session: int = 0) -> None:
        """Write a raw line to one session (protocol-violation tests)."""
        self.sessions[session].writer.write(line.encode("utf-8") + b"\n")

    # -- connection handling -----------------------------------------------------------------------------------
    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._conn_tasks.add(task)
        sess = FakeSession(id=f"s{next(self.session_ids)}", writer=writer)
        try:
            if len([s for s in self.sessions if not s.closed]) >= self.max_clients:
                sess.send({"type": "error", "code": "busy", "message": f"at most {self.max_clients} sessions"})
                return
            self.sessions.append(sess)
            await self._serve(sess, reader)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except asyncio.CancelledError:
            pass
        finally:
            self._close_session(sess)
            if task is not None:
                self._conn_tasks.discard(task)

    async def _serve(self, sess: FakeSession, reader: asyncio.StreamReader) -> None:
        try:
            first = await asyncio.wait_for(reader.readline(), self.hello_timeout_s)
        except TimeoutError:
            sess.send({"type": "error", "code": "unauthorized", "message": "hello not received in time"})
            return
        except ValueError:
            sess.send({"type": "error", "code": "bad_request", "message": "line exceeds max_line_bytes"})
            return
        if not first:
            return
        if len(first) > HELLO_MAX_BYTES:
            sess.send({"type": "error", "code": "bad_request", "message": "hello line too long"})
            return
        if not self._hello(sess, first):
            return
        while not sess.closed:
            try:
                line = await reader.readline()
            except ValueError:
                sess.send({"type": "error", "code": "bad_request", "message": f"line exceeds max_line_bytes ({self.max_line_bytes})"})
                return
            if not line:
                return
            if not line.strip():
                continue
            try:
                req = json.loads(line)
            except ValueError as exc:
                sess.send({"type": "error", "code": "bad_request", "message": f"malformed JSON: {exc}"})
                continue
            if not isinstance(req, dict) or not isinstance(req.get("id"), (str, int)) or not isinstance(req.get("op"), str):
                sess.send({"type": "error", "code": "bad_request", "message": 'request needs a string "id" and "op"'})
                continue
            args = req.get("args") if isinstance(req.get("args"), dict) else {}
            self.requests.append((sess.id, req["op"], args))
            self._dispatch(sess, req["id"], req["op"], args)

    def _hello(self, sess: FakeSession, line: bytes) -> bool:
        try:
            req = json.loads(line)
        except ValueError:
            sess.send({"type": "error", "code": "unauthorized", "message": "first line must be a hello request"})
            return False
        if not isinstance(req, dict) or req.get("op") != "hello":
            sess.send({"type": "error", "code": "unauthorized", "message": "hello must be the first request"})
            return False
        args = req.get("args") if isinstance(req.get("args"), dict) else {}
        self.hellos.append({k: ("<redacted>" if k == "token" else v) for k, v in args.items()})
        if not secrets.compare_digest(str(args.get("token", "")), self.token):
            sess.send({"type": "error", "code": "unauthorized", "message": "wrong or missing token"})
            return False
        proto = args.get("protocol")
        if not isinstance(proto, (int, float)) or int(proto) != self.protocol:
            sess.send({"type": "error", "code": "protocol_mismatch", "message": f"server speaks protocol {self.protocol}, client sent {proto}"})
            return False
        sess.authenticated = True
        sess.role = str(args.get("role", ""))
        sess.client = str(args.get("client", ""))
        sess.send({"type": "response", "id": req.get("id"), "ok": True, "result": {
            "session": sess.id, "protocol": self.protocol, "mod_version": self.mod_version,
            "minecraft_version": self.minecraft_version, "dev_mode": True, "world_loaded": self.world.world is not None,
            "gate": dict(self.gates), "channels": [c.value for c in PushChannel], "ops": sorted(self.handlers),
            "session_ops": ["hello", "subscribe", "unsubscribe", "clock.sync", "bye"],
            "server_wall_ms": int(time.time() * 1000), "server_mono_ns": time.monotonic_ns(),
        }})
        return True

    # -- dispatch -------------------------------------------------------------------------------------------------
    def _refusal(self, level: GateLevel) -> str | None:
        order = {GateLevel.READ: ("read",), GateLevel.MUTATE: ("read", "mutate"), GateLevel.TICK: ("read", "mutate", "tick"),
                 GateLevel.REMOTE_INPUT: ("read", "mutate", "remote_input")}
        for key in order.get(level, ()):
            if self.gates.get(key):
                return self.gates[key]
        return None

    def _dispatch(self, sess: FakeSession, rid: Any, op: str, args: dict[str, Any]) -> None:
        if op == "hello":
            sess.send(self._err(rid, "conflict", "already authenticated"))
            return
        if op == "subscribe":
            self._subscribe(sess, rid, args)
            return
        if op == "unsubscribe":
            chans = args.get("channels")
            if not chans:
                sess.channels.clear()
                sess.filters.clear()
            else:
                for c in chans:
                    sess.channels.discard(c)
                    sess.filters.pop(c, None)
            sess.send(self._ok(rid, {"subscribed": sorted(sess.channels)}))
            return
        if op == "clock.sync":
            sess.send(self._ok(rid, {"t0_ns": args.get("t0_ns"), "wall_ms": int(time.time() * 1000), "mono_ns": time.monotonic_ns(),
                                     "frame": self.tick["frame"], "server_tick": self.tick["server_tick"]}))
            return
        if op == "bye":
            sess.send(self._ok(rid, {"bye": True}))
            self._close_session(sess)
            return
        handler = self.handlers.get(op)
        if handler is None:
            sess.send(self._err(rid, "unknown_op", f"unknown op {op}"))
            return
        spec = OP_TABLE.get(op)
        refusal = self._refusal(spec.level) if spec is not None else None
        if refusal is not None:
            sess.send(self._err(rid, refusal, f"gate refused: {refusal}"))
            return
        self._spawn(self._run_handler(sess, rid, op, args, handler))

    async def _run_handler(self, sess: FakeSession, rid: Any, op: str, args: dict[str, Any], handler: Handler) -> None:
        delay = self.response_delays.get(op)
        if delay:
            await asyncio.sleep(delay)
        ctx = FakeOpContext(server=self, session=sess, request_id=rid, op=op)
        try:
            res = handler(ctx, args)
            if asyncio.iscoroutine(res) or isinstance(res, asyncio.Future):
                res = await res
            sess.send(self._ok(rid, res))
        except FakeOpError as exc:
            sess.send(self._err(rid, exc.code, exc.message))
        except (KeyError, TypeError, ValueError) as exc:
            sess.send(self._err(rid, "bad_request", f"{op}: {exc}"))

    @staticmethod
    def _ok(rid: Any, result: Any) -> dict[str, Any]:
        return {"type": "response", "id": rid, "ok": True, "result": result}

    @staticmethod
    def _err(rid: Any, code: str, message: str) -> dict[str, Any]:
        return {"type": "response", "id": rid, "ok": False, "error": {"code": code, "message": message, "detail": None}}

    def _subscribe(self, sess: FakeSession, rid: Any, args: dict[str, Any]) -> None:
        chans = args.get("channels")
        valid = {c.value for c in PushChannel}
        if not isinstance(chans, list):
            sess.send(self._err(rid, "bad_request", "args.channels must be an array of channel names"))
            return
        for c in chans:
            if c not in valid:
                sess.send(self._err(rid, "bad_request", f"unknown channel {c!r}"))
                return
        for c in chans:
            sess.channels.add(c)
            sess.filters.pop(c, None)
        flt = args.get("filter")
        if isinstance(flt, dict):
            for c, names in flt.items():
                if c not in valid or not isinstance(names, list):
                    sess.send(self._err(rid, "bad_request", f"bad filter for {c}"))
                    return
                sess.filters[c] = set(str(n) for n in names)
        sess.send(self._ok(rid, {"subscribed": sorted(sess.channels), "filters": {k: sorted(v) for k, v in sess.filters.items()}}))

    # -- pushes ------------------------------------------------------------------------------------------------------
    def publish(self, channel: str, msg: Mapping[str, Any]) -> int:
        """Push ``msg`` on ``channel`` to every subscribed session (filters applied); returns deliveries."""
        n = 0
        for s in self.sessions:
            if s.closed or not s.authenticated or channel not in s.channels:
                continue
            flt = s.filters.get(channel)
            if flt is not None:
                key = msg.get("event" if channel == PushChannel.EVENTS.value else "kind")
                if key not in flt:
                    continue
            s.seq[channel] = s.seq.get(channel, 0) + 1
            s.send({"type": "push", "ch": channel, "seq": s.seq[channel], "msg": dict(msg)})
            n += 1
        return n

    def publish_event(self, event: str, data: Mapping[str, Any], *, side: str = "server") -> dict[str, Any]:
        w = self.world.world or {}
        msg = {"schema": SCHEMA_EVENT, "seq": next(self.event_seq), "event": event, "side": side,
               "wall_ms": int(time.time() * 1000), "mono_ns": time.monotonic_ns(),
               "server_tick": w.get("server_tick"), "world_time": w.get("world_time"), "data": dict(data)}
        self.publish(PushChannel.EVENTS.value, msg)
        return msg

    def publish_labels(self, frame: int, boxes: Sequence[Mapping[str, Any]] = (), **extra: Any) -> dict[str, Any]:
        msg = {"schema": SCHEMA_LABELS, "frame": frame, "wall_ms": int(time.time() * 1000), "mono_ns": time.monotonic_ns(),
               "client_tick": self.tick["client_tick"], "tick_delta": 0.5, "server_tick": self.tick["server_tick"],
               "fb": [2560, 1440], "window": [1280, 720], "gui_scale": 2,
               "camera": {"pos": [10.3, 65.62, 4.1], "yaw": 47.3, "pitch": 12.0, "fov": 70.0, "third_person": False},
               "screen": None, "hud_hidden": False, "paused": False, "dropped": 0, "boxes": [dict(b) for b in boxes]}
        msg.update(extra)
        self.publish(PushChannel.LABELS.value, msg)
        return msg

    # -- default handlers ------------------------------------------------------------------------------------------
    def _install_default_handlers(self) -> None:
        h = self.handlers
        w = self.world

        def need_world() -> dict[str, Any]:
            if w.world is None:
                raise FakeOpError("no_world", "no world is loaded")
            return w.world

        h["ping"] = lambda c, a: {"pong": True, "echo": a, "wall_ms": int(time.time() * 1000)}
        h["status"] = lambda c, a: {"mod_version": self.mod_version, "gates": dict(self.gates), "sessions": len(self.sessions),
                                    "components": {"oracle": "ok", "scenario": "ok", "label": "ok", "tick": "ok", "validate": "ok"}}
        h["ops.list"] = lambda c, a: [{"op": s.name, "level": s.level.value, "thread": "IO", "owner": "fake", "async": False, "summary": ""} for s in OP_TABLE.values() if s.level is not GateLevel.SESSION]
        h["state.player"] = lambda c, a: (need_world() and (None if w.player is None or (a.get("player") not in (None, w.player.get("name"))) else dict(w.player)))
        h["state.world"] = lambda c, a: dict(need_world())
        h["state.blocks"] = lambda c, a: {"blocks": list(w.blocks), "truncated": False, "matched": len(w.blocks), "unloaded_chunks": 0,
                                          "dimension": a.get("dimension", "minecraft:overworld"), "min": a.get("min"), "max": a.get("max")}
        h["state.entities"] = lambda c, a: {"entities": list(w.entities)}

        def structures(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            need_world()
            kinds = set(a.get("kinds") or [])
            dim = a.get("dimension")
            out = [s for s in w.structures if (not kinds or s["kind"] in kinds) and (dim is None or s["dimension"] == dim)]
            if a.get("bastion_type"):
                out = [s for s in out if s.get("bastion_type") == a["bastion_type"]]
            return {"structures": out[: int(a.get("max", 8))]}

        h["state.structures"] = structures
        h["structures.locate"] = structures

        def eye(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            need_world()
            d = dict(w.eye_target)
            if a.get("from") is not None:
                d["from"] = list(a["from"])
            return d

        h["state.eye_target"] = eye
        h["state.dragon"] = lambda c, a: dict(w.dragon)

        def snapshot(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            world = need_world()
            return {"player": w.player, "world": dict(world), "entities": list(w.entities), "dragon": dict(w.dragon),
                    "tick": self._tick_status(), "server_tick": self.tick["server_tick"]}

        h["state.snapshot"] = snapshot

        def command(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            need_world()
            cmd = a["command"]
            if not isinstance(cmd, str) or not cmd:
                raise FakeOpError("bad_request", "missing 'command'")
            # OracleOps.worldCommand: the target is ``player``; ``as_player`` is a JSON boolean
            # (Json.b -> getAsBoolean), defaulting to "a player is connected"
            ap = a.get("as_player")
            if ap is not None and not isinstance(ap, bool):
                raise FakeOpError("bad_request", "as_player must be a boolean")
            name = a.get("player")
            if name is not None and (w.player is None or name != w.player.get("name")):
                raise FakeOpError("not_available", f"no player named {name!r}")
            as_player = ap if ap is not None else w.player is not None
            if as_player and w.player is None:
                raise FakeOpError("not_available", "as_player: no player is connected")
            self.commands.append(cmd)
            self.command_args.append({"command": cmd, "source": (w.player or {}).get("name") if as_player else "server"})
            return {"result": 1, "feedback": [f"Executed {cmd}"]}

        h["world.command"] = command
        # scenarios
        h["scenario.list"] = lambda c, a: [dict(s) for s in self.scenarios]
        h["scenario.start"] = self._scenario_start
        h["scenario.status"] = lambda c, a: dict(self.active_scenario or self.last_scenario) if (self.active_scenario or self.last_scenario) else None
        h["scenario.stop"] = lambda c, a: self.finish_scenario("aborted")
        h["scenario.reset"] = self._scenario_reset
        h["kit.list"] = lambda c, a: [{"id": "fortress", "slots": {}}, {"id": "dragon", "slots": {}}]
        h["kit.apply"] = lambda c, a: {"applied": a["kit"], "inventory": []}
        # labels
        h["labels.configure"] = self._labels_configure
        h["labels.status"] = lambda c, a: {"frame": self.tick["frame"], "fps": 60.0, "enabled": True, "sink": self.label_settings.get("sink"), "file": None}
        h["labels.snapshot"] = lambda c, a: self.publish_labels_once()
        # tick
        h["tick.status"] = lambda c, a: self._tick_status()
        h["tick.freeze"] = lambda c, a: self._tick_set_frozen(True)
        h["tick.unfreeze"] = lambda c, a: self._tick_set_frozen(False)
        h["tick.rate"] = self._tick_rate
        h["tick.step"] = self._tick_step
        h["tick.step_observe"] = self._tick_step_observe
        # validation
        h["validate.list"] = lambda c, a: [dict(e) for e in self.experiments]
        h["validate.run"] = self._validate_run
        h["validate.status"] = lambda c, a: ({"run_id": self.active_experiment["run_id"], "experiment": self.active_experiment["experiment"]["id"],
                                              "samples": len(self.active_experiment["samples"]), "state": "running"} if self.active_experiment else None)
        h["validate.mark"] = self._validate_mark
        h["validate.abort"] = self._validate_abort
        h["validate.results"] = lambda c, a: [dict(r) for r in self.results]
        # frame export (the frames themselves travel on the mod's frame socket) and client control:
        # both off, as in a mod config without frame_export.enabled / allow_client_quit
        h["frame.status"] = lambda c, a: {"installed": False, "enabled": False, "state": "off", "port": None, "clients": 0}
        h["client.quit"] = self._client_quit

    def _client_quit(self, c: Any, a: dict[str, Any]) -> Any:
        raise FakeOpError("client_quit_disabled", "client.quit is off (set \"allow_client_quit\": true in config/rsg-practice.json and restart the game)")

    # -- scenario engine -----------------------------------------------------------------------------------------
    def _scenario_def(self, sid: str) -> dict[str, Any]:
        for s in self.scenarios:
            if s["id"] == sid:
                return s
        raise FakeOpError("bad_request", f"unknown scenario {sid!r}")

    def _scenario_start(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        d = self._scenario_def(str(a["id"]))
        if self.active_scenario is not None:
            self.finish_scenario("aborted")
        variant = int(a.get("variant", 0))
        params = dict(d.get("params") or {})
        params.update(a.get("params") or {})
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        w = self.world.world or {}
        rec = {
            "schema": SCHEMA_SCENARIO_RECORD, "run_id": f"sc-{stamp}-{d['id']}-v{variant}-{secrets.token_hex(2)}",
            "scenario": d["id"], "phase": d.get("phase"), "variant": variant, "kit": a.get("kit", d.get("kit")), "params": params,
            "world": {"seed": w.get("seed"), "level_name": w.get("level_name"), "difficulty": w.get("difficulty")},
            "started_at": _now_iso(), "start_server_tick": self.tick["server_tick"], "start_igt_ticks": w.get("igt_ticks"),
            "anchors": {}, "setup": {"structure": None, "generated": False, "notes": None},
            "outcome": None, "finished_at": None, "duration_ticks": None, "duration_igt_ticks": None,
            "success": [{"kind": "inventory_count", "item": "minecraft:blaze_rod", "min": 7, "met": False, "met_at_tick": None}],
            "fail": [{"kind": "event", "event": "death", "met": False, "met_at_tick": None}],
            "stats": {"deaths": 0, "damage_taken": 0.0, "events": {}}, "fact_ids": list(d.get("fact_ids") or []),
        }
        self.active_scenario = rec
        self.publish(PushChannel.SCENARIO.value, {"kind": "scenario_started", "record": dict(rec)})
        return dict(rec)

    def _scenario_reset(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        cur = self.active_scenario or self.last_scenario
        if cur is None:
            raise FakeOpError("conflict", "no scenario to reset")
        return self._scenario_start(c, {"id": cur["scenario"], "variant": cur["variant"], "kit": cur["kit"], "params": cur["params"]})

    def finish_scenario(self, outcome: str, *, duration_ticks: int = 400, deaths: int = 0) -> dict[str, Any]:
        """End the active scenario with ``outcome`` and push ``scenario_finished``."""
        rec = self.active_scenario
        if rec is None:
            raise FakeOpError("conflict", "no scenario is running")
        rec = dict(rec)
        rec.update({"outcome": outcome, "finished_at": _now_iso(), "duration_ticks": duration_ticks, "duration_igt_ticks": duration_ticks})
        rec["stats"] = dict(rec["stats"], deaths=deaths)
        self.active_scenario = None
        self.last_scenario = rec
        self.publish(PushChannel.SCENARIO.value, {"kind": "scenario_finished", "record": dict(rec)})
        return dict(rec)

    # -- labels ------------------------------------------------------------------------------------------------------
    def _labels_configure(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        if a.get("reset"):
            self.label_settings = {"every_n_frames": 1, "categories": ["entity", "lava"], "sink": "stream"}
        else:
            self.label_settings.update({k: v for k, v in a.items() if k != "reset"})
        return dict(self.label_settings)

    def publish_labels_once(self) -> dict[str, Any]:
        self.tick["frame"] += 1
        return self.publish_labels(self.tick["frame"])

    # -- tick engine (PROTOCOL.md section 11) ----------------------------------------------------------------------
    def _tick_status(self) -> dict[str, Any]:
        t = self.tick
        return {"frozen": t["frozen"], "tps": t["tps"], "stepping": False, "pending_steps": 0, "server_tick": t["server_tick"],
                "client_tick": t["client_tick"], "gate": self.gates.get("tick"), "frame": t["frame"], "client_available": True, "client_paused": False}

    def _tick_push(self, kind: str, **extra: Any) -> None:
        t = self.tick
        msg = {"kind": kind, "server_tick": t["server_tick"], "client_tick": t["client_tick"], "tps": t["tps"], "pending_steps": 0}
        msg.update(extra)
        self.publish(PushChannel.TICK.value, msg)

    def _tick_set_frozen(self, frozen: bool) -> dict[str, Any]:
        self.tick["frozen"] = frozen
        self._tick_push("frozen" if frozen else "unfrozen")
        return self._tick_status()

    def _tick_rate(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        tps = float(a["tps"])
        if not _TICK_MIN_TPS <= tps <= _TICK_MAX_TPS:
            raise FakeOpError("bad_request", f"tps must be in [{_TICK_MIN_TPS}, {_TICK_MAX_TPS}]")
        self.tick["tps"] = tps
        self._tick_push("rate")
        return self._tick_status()

    def _do_step(self, a: dict[str, Any]) -> dict[str, Any]:
        t = self.tick
        if not t["frozen"]:
            raise FakeOpError("conflict", "tick.step requires frozen")
        n = int(a.get("n", 1))
        if n < 1 or n > t["max_step"]:
            raise FakeOpError("bad_request", f"n must be in 1..{t['max_step']}")
        lockstep = bool(a.get("lockstep", True))
        t["server_tick"] += n
        if lockstep:
            t["client_tick"] += n
        t["frame"] += 3 * n
        if self.world.world is not None:
            self.world.world["server_tick"] = t["server_tick"]
            self.world.world["world_time"] = self.world.world.get("world_time", 0) + n
        res = {"stepped": n, "requested": n, "lockstep": lockstep, "degraded_ticks": 0,
               "frame": t["frame"] if a.get("await_frame") else None, "server_tick": t["server_tick"],
               "world_time": (self.world.world or {}).get("world_time"), "client_tick": t["client_tick"], "wall_ms_elapsed": 1}
        self._tick_push("stepped", step=res)
        return res

    def _tick_step(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        res = self._do_step(a)
        if a.get("wait", True) is False:
            return {"queued": True, "pending_steps": 0, "server_tick": self.tick["server_tick"]}
        return res

    def _tick_step_observe(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        step = self._do_step(a)
        snap = self.handlers["state.snapshot"](c, dict(a.get("observe") or {}))
        return {"step": step, "snapshot": snap}

    # -- validation engine (PROTOCOL.md section 10) -----------------------------------------------------------------
    def _experiment(self, target: str) -> dict[str, Any]:
        for e in self.experiments:
            if target in (e["id"], e.get("validation_id")) or target in (e.get("fact_ids") or []):
                return e
        raise FakeOpError("bad_request", f"no experiment matches {target!r} (experiment id, V-id or fact id)")

    def result_doc(self, run: Mapping[str, Any], verdict: str) -> dict[str, Any]:
        e = run["experiment"]
        w = self.world.world or {}
        return {
            "schema": SCHEMA_VALIDATION_RESULT, "run_id": run["run_id"], "experiment": e["id"], "validation_id": e.get("validation_id"),
            "fact_ids": list(e.get("fact_ids") or []), "mode": e.get("mode", "automatic"), "operator": run.get("operator"),
            "minecraft_version": self.minecraft_version, "mod_version": self.mod_version,
            "world": {"seed": w.get("seed"), "difficulty": w.get("difficulty"), "level_name": w.get("level_name")},
            "params": dict(run.get("params") or {}), "started_at": run["started_at"], "finished_at": _now_iso(),
            "start_server_tick": run["start_server_tick"], "samples": list(run["samples"]), "marks": list(run["marks"]),
            "summary": {"samples": len(run["samples"])}, "measured_values": {f: None for f in (e.get("fact_ids") or [])},
            "verdict": verdict, "notes": None,
        }

    def _validate_run(self, c: FakeOpContext, a: dict[str, Any]) -> Any:
        if self.world.world is None:
            raise FakeOpError("no_world", "no world is loaded")
        e = self._experiment(str(a["experiment"]))
        if self.active_experiment is not None:
            raise FakeOpError("conflict", "an experiment is already running")
        params = dict(e.get("params") or {})
        params.update(a.get("params") or {})
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        run_id = f"vr-{stamp}-{e['id']}-{secrets.token_hex(2)}"
        vid = e.get("validation_id") or "misc"
        path = (self.result_dir / vid / f"{run_id}.json") if self.result_dir is not None else Path("rsg-practice/validation_results") / vid / f"{run_id}.json"
        run = {"run_id": run_id, "experiment": e, "params": params, "operator": a.get("operator"), "started_at": _now_iso(),
               "start_server_tick": self.tick["server_tick"], "samples": [], "marks": [], "result_path": str(path), "progress": None,
               "done": asyncio.get_running_loop().create_future()}
        if a.get("wait"):
            run["progress"] = c.progress
        self.active_experiment = run
        self.publish(PushChannel.VALIDATE.value, {"kind": "validate_started", "run_id": run_id, "experiment": e["id"]})
        head = {"run_id": run_id, "experiment": e["id"], "validation_id": e.get("validation_id"), "result_path": str(path), "queued": []}
        if self.auto_finish_experiments:
            self._spawn(self._auto_run(run))
        if not a.get("wait"):
            return head

        async def wait_done() -> dict[str, Any]:
            doc = await run["done"]
            return dict(head, result=doc)

        return wait_done()

    async def _auto_run(self, run: dict[str, Any]) -> None:
        for i in range(self.experiment_samples):
            await asyncio.sleep(0.005)
            self.add_sample({"height": 5 + i}, {"damage": 0.0, "boat_survived": True})
        await asyncio.sleep(0.005)
        if self.active_experiment is run:
            self.finish_experiment("supports")

    def add_sample(self, params: Mapping[str, Any], measured: Mapping[str, Any], outcome: str = "ok") -> dict[str, Any]:
        run = self.active_experiment
        if run is None:
            raise FakeOpError("conflict", "no experiment is running")
        s = {"i": len(run["samples"]), "server_tick": self.tick["server_tick"], "wall_ms": int(time.time() * 1000),
             "params": dict(params), "measured": dict(measured), "outcome": outcome}
        run["samples"].append(s)
        self.publish(PushChannel.VALIDATE.value, {"kind": "validate_sample", "run_id": run["run_id"], "sample": s})
        if run["progress"] is not None:
            run["progress"]({"run_id": run["run_id"], "samples": len(run["samples"])})
        return s

    def finish_experiment(self, verdict: str = "supports") -> dict[str, Any]:
        """Finish the active experiment: write the file (with ``result_dir``) and push ``validate_finished``."""
        run = self.active_experiment
        if run is None:
            raise FakeOpError("conflict", "no experiment is running")
        doc = self.result_doc(run, verdict)
        if self.result_dir is not None:
            p = Path(run["result_path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        self.active_experiment = None
        self.results.append({"run_id": run["run_id"], "experiment": run["experiment"]["id"], "validation_id": run["experiment"].get("validation_id"),
                             "path": run["result_path"], "verdict": verdict})
        self.publish(PushChannel.VALIDATE.value, {"kind": "validate_finished", "run_id": run["run_id"], "result_path": run["result_path"], "result": doc})
        if not run["done"].done():
            run["done"].set_result(doc)
        return doc

    def _validate_mark(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        run = self.active_experiment
        if run is None:
            raise FakeOpError("conflict", "no experiment is running")
        key = a.get("key")
        if not key:
            raise FakeOpError("bad_request", "missing 'key'")
        m = {"key": key, "value": a.get("value"), "server_tick": self.tick["server_tick"]}
        run["marks"].append(m)
        self.marks.append((key, a.get("value")))
        self.publish(PushChannel.VALIDATE.value, {"kind": "validate_mark", "run_id": run["run_id"], "mark": m})
        if key in ("done", "stop"):
            self.finish_experiment("inconclusive")
        return {"marks": len(run["marks"])}

    def _validate_abort(self, c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
        if self.active_experiment is None:
            raise FakeOpError("conflict", "no experiment is running")
        return self.finish_experiment("aborted")


# --- rulesets and clients -----------------------------------------------------------------------------------------


class FakeRemoteInput:
    """The mod's remote-input engine as PROTOCOL.md section 14 documents it (no client, no frames).

    ``applied`` records every accepted event in order (what the render thread would apply);
    ``releases`` every hard release with its reason. Tests drive the mod-side triggers with
    :meth:`suspend` (focus gain / a real key: ``operator_focus`` / ``operator_input``) and
    :meth:`lapse` (heartbeat timeout). Denied keys mirror the mod defaults: F3+C, the chat (T)
    and command (/) keys and the fullscreen key (F11).
    """

    DENY_CHAT = (84, 47)
    DENY_FULLSCREEN = 300

    def __init__(self, server: "FakePracticeServer") -> None:
        self.server = server
        self.phase = "idle"
        self.owner: str | None = None
        self.lease: str | None = None
        self.reason: str | None = None
        self.keys: set[int] = set()
        self.buttons: set[int] = set()
        self.applied: list[dict[str, Any]] = []
        self.releases: list[str] = []
        self.heartbeats = 0
        self.fps = 60.0
        self.focused = False
        self.window = (854, 480)
        self.last_frame_age_ms = 5

    # -- triggers -------------------------------------------------------------------------------------------
    def _push(self, kind: str, reason: str | None, **extra: Any) -> None:
        msg = {"kind": kind, "reason": reason, "session": self.owner, "phase": self.phase}
        msg.update(extra)
        self.server.publish(PushChannel.INPUT.value, msg)

    def _release(self, why: str) -> list[int]:
        held = sorted(self.keys)
        self.keys.clear()
        self.buttons.clear()
        self.releases.append(why)
        self._push("released", why, held=held)
        return held

    def suspend(self, reason: str = "operator_focus") -> None:
        if self.phase != "engaged":
            return
        self._release(reason)
        self.phase, self.reason = "suspended", reason
        self._push("suspended", reason)

    def lapse(self) -> None:
        self.suspend("heartbeat_timeout")

    def disengage(self, why: str) -> None:
        if self.phase == "idle":
            return
        self._release(why)
        self.phase, self.reason = "idle", why
        self._push("disengaged", why)
        self.owner = self.lease = None

    def on_session_closed(self, session: str) -> None:
        if self.owner == session:
            self.disengage("session_closed")

    # -- handlers -------------------------------------------------------------------------------------------
    def _check(self, c: FakeOpContext, a: Mapping[str, Any], *, need_engaged: bool) -> None:
        if self.phase == "idle" or self.owner is None:
            raise FakeOpError("not_engaged", "remote input is not engaged (call input.engage)")
        if self.owner != c.session.id or not secrets.compare_digest(str(a.get("lease", "")), str(self.lease)):
            raise FakeOpError("not_engaged", "lease does not match the current engagement")
        if need_engaged and self.phase == "suspended":
            raise FakeOpError("suspended", f"remote input is suspended ({self.reason}); call input.engage again")

    def status(self) -> dict[str, Any]:
        return {"phase": self.phase, "engaged": self.phase == "engaged", "session": self.owner, "reason": self.reason,
                "held": sorted(self.keys), "held_buttons": sorted(self.buttons), "fps": self.fps, "focused": self.focused,
                "frame": len(self.applied), "last_frame_age_ms": self.last_frame_age_ms, "queued": 0}

    def install(self, h: dict[str, Handler]) -> None:
        def engage(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            if self.phase == "engaged" and self.owner not in (None, c.session.id):
                raise FakeOpError("conflict", f"remote input is engaged by session {self.owner}")
            t = int(a.get("heartbeat_timeout_ms", 500))
            if not 250 <= t <= 5000:
                raise FakeOpError("bad_request", "heartbeat_timeout_ms must be in [250, 5000]")
            if self.phase != "idle":
                self._release("re-engage")
            self.phase, self.owner, self.reason = "engaged", c.session.id, None
            self.lease = secrets.token_hex(16)
            self._push("engaged", None)
            return {"lease": self.lease, "session": c.session.id, "heartbeat_timeout_ms": t, "window": list(self.window),
                    "fb": [self.window[0] * 2, self.window[1] * 2], "gui_scale": 2.0, "mouse_sensitivity": 0.5, "invert_y": False,
                    "smooth_camera": False, "deg_per_count": 0.15, "max_fps": 60, "vsync": False, "focused": self.focused,
                    "screen": None, "fps": self.fps, "frame": len(self.applied)}

        def events(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            self._check(c, a, need_engaged=True)
            evs = a.get("events")
            if not isinstance(evs, list):
                raise FakeOpError("bad_request", "args.events must be an array")
            held = set(self.keys)
            for i, e in enumerate(evs):
                t = e.get("t")
                if t not in ("key", "button", "look", "cursor", "scroll", "char"):
                    raise FakeOpError("bad_request", f"events[{i}].t")
                if t == "cursor" and not (0 <= e["x"] < self.window[0] and 0 <= e["y"] < self.window[1]):
                    raise FakeOpError("bad_request", f"out_of_window: events[{i}]")
                if t == "key":
                    code = int(e["code"])
                    if not 32 <= code <= 348 or e.get("action") not in ("down", "up"):
                        raise FakeOpError("bad_request", f"events[{i}] key")
                    if e["action"] == "down":
                        if (code == 67 and 292 in held) or (code == 292 and 67 in held):
                            raise FakeOpError("denied", "F3+C (debug crash) is refused")
                        if code in self.DENY_CHAT or code == self.DENY_FULLSCREEN:
                            raise FakeOpError("denied", f"key {code} is refused")
                        held.add(code)
                    else:
                        held.discard(code)
            for e in evs:
                if e["t"] == "key":
                    (self.keys.add if e["action"] == "down" else self.keys.discard)(int(e["code"]))
                elif e["t"] == "button":
                    (self.buttons.add if e["action"] == "down" else self.buttons.discard)(int(e["button"]))
                self.applied.append(dict(e))
            return {"accepted": len(evs), "seq": a.get("seq"), "queued": 0}

        def heartbeat(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            self._check(c, a, need_engaged=False)
            self.heartbeats += 1
            if self.phase == "engaged":
                listed_k, listed_b = set(a.get("held") or []), set(a.get("held_buttons") or [])
                for k in sorted(self.keys - listed_k):
                    self.keys.discard(k)
                    self.applied.append({"t": "key", "code": k, "action": "up", "reconciled": True})
                for b in sorted(self.buttons - listed_b):
                    self.buttons.discard(b)
                    self.applied.append({"t": "button", "button": b, "action": "up", "reconciled": True})
            return self.status()

        def release_all(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            held = self._release("client: " + str(a.get("reason", "release_all")))
            return {"released": held, "phase": self.phase}

        def disengage(c: FakeOpContext, a: dict[str, Any]) -> dict[str, Any]:
            if self.phase == "idle":
                return {"disengaged": False, "phase": "idle"}
            self._check(c, a, need_engaged=False)
            self.disengage("client")
            return {"disengaged": True, "phase": "idle"}

        h["input.engage"] = engage
        h["input.events"] = events
        h["input.heartbeat"] = heartbeat
        h["input.release_all"] = release_all
        h["input.disengage"] = disengage
        h["input.status"] = lambda c, a: self.status()


def practice_rulesets() -> dict[str, Ruleset]:
    """The three process kinds that may hold a practice client."""
    return {
        "validation": Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, run_id="test-practice-validation"),
        "teacher": Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER, run_id="test-practice-teacher"),
        "training": Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, run_id="test-practice-training"),
    }


def client_tokens(ruleset: Ruleset, *channels: Channel) -> tuple[CapabilityToken, ...]:
    """STATE_FULL plus ``channels`` (never SYNC_STEPPING: only TrainingMode mints that)."""
    want = (Channel.MINEFLAYER_STATE_FULL, *channels)
    return tuple(ruleset.require(ch) for ch in want if ch is not Channel.SYNC_STEPPING)


def make_client(server: FakePracticeServer, *tokens: CapabilityToken, publish: Callable[[Any], Any] | None = None, **config: Any) -> Any:
    """A :class:`~rsg.practice.client.PracticeOracleClient` for ``server`` (token from its env)."""
    from .client import PracticeOracleClient

    return PracticeOracleClient(*tokens, config=server.client_config(**config), env=server.env(), publish=publish)
