"""FakeBridge: an in-process bridge speaking protocol v1 over :class:`MemoryTransport`.

TEST DOUBLE, never used at run time. It lets the Python client, the StateSources, the
StateActuator and the teacher recorder run without Node or a Minecraft server. Its toy world is a
voxel dict plus entities; snapshots are built with the same line-of-sight geometry as the bridge
(:mod:`rsg.bodies.state.los`), so occluded entities really are filtered. Time is simulated: an
action that takes N ticks advances the fake clock by N ticks at once and streams snapshots.
Movement speed, dig time and reach here are toy values, not game facts.

Like the real bridge, snapshots stream from the tick after ``subscribe`` (the subscribe reply
pushes none), so a client must pull or wait for its first snapshot.

Fault injection: :meth:`fail_next`, :meth:`drop_connection`, ``leak_privileged``,
``freeze_fails`` (the server does not confirm a freeze).
"""

import asyncio
import json
import math
from dataclasses import dataclass, field
from typing import Any

from rsg.core.input_policy import PAUSE_ONLY_CHORDS, RULESET_DENIED_CHORDS, RULESET_DENIED_WIDGETS

from .los import (
    MARK,
    PASS,
    STOP,
    Cell,
    box_in_frustum,
    camera_basis,
    entity_box,
    entity_visibility,
    frustum_tangents,
    raycast,
    view_direction,
    visible_surface,
    within_entity_render_distance,
)
from .protocol import CONTROL_NAMES, PROTOCOL_VERSION, RpcErrorCode

TOY_WALK_PER_TICK = 0.2
TOY_DIG_TICKS = 6
DENIED_WIDGETS = RULESET_DENIED_WIDGETS
DENIED_CHORDS = frozenset(c.value for c in RULESET_DENIED_CHORDS | PAUSE_ONLY_CHORDS)
PASS_NAMES = frozenset({"air", "cave_air", "glass", "oak_leaves", "grass", "torch"})
MARK_NAMES = frozenset({"water", "fire", "soul_fire"})
FLUIDS = frozenset({"water", "lava"})
NO_OUTLINE = frozenset({"air", "cave_air", "void_air", "water", "lava"})
CHEST_WINDOWS = {"chest": ("minecraft:generic_9x3", 27)}
TOY_BLOCK_ITEMS = frozenset({"minecraft:cobblestone", "minecraft:obsidian", "minecraft:dirt", "minecraft:netherrack"})
TICKING_TYPES = {"spawner": "mob_spawner", "chest": "chest", "furnace": "furnace", "hopper": "hopper"}
PIE_TREE: dict[str, list[str]] = {
    "root": ["tick", "gameRenderer", "sound"],
    "root.tick": ["level", "connection"],
    "root.tick.level": ["entities", "chunkSource", "tickPending"],
}
REQUIRED_SECTIONS = ("camera", "los", "render", "f3", "smoothing", "windows", "player", "world", "freeze", "pie")
_NO_PUSH = frozenset({"hello", "status", "subscribe", "unsubscribe", "snapshot"})


class FakeRpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class FakeEntity:
    id: int
    name: str
    pos: tuple[float, float, float]
    width: float = 0.6
    height: float = 1.95
    kind: str = "mob"
    item: dict[str, Any] | None = None
    tags: list[str] = field(default_factory=list)
    vel: tuple[float, float, float] = (0.0, 0.0, 0.0)


@dataclass
class FakeWorldState:
    """The toy world. Tests mutate it directly between calls."""

    blocks: dict[tuple[int, int, int], str] = field(default_factory=dict)
    loaded_half_extent: int = 64
    pos: tuple[float, float, float] = (0.5, 64.0, 0.5)
    yaw: float = 0.0  # Mineflayer radians
    pitch: float = 0.0
    health: float = 20.0
    absorption: float = 0.0
    food: int = 20
    saturation: float = 5.0
    air_ticks: int = 300
    armor: int = 0
    xp_level: int = 0
    effects: list[dict[str, Any]] = field(default_factory=list)
    on_fire: bool = False
    vehicle: str | None = None
    attack_speed: float | None = 4.0
    dead: bool = False
    dimension: str = "minecraft:overworld"
    entities: list[FakeEntity] = field(default_factory=list)
    inventory: list[dict[str, Any] | None] = field(default_factory=lambda: [None] * 46)
    selected_slot: int = 0
    controls: dict[str, bool] = field(default_factory=dict)
    window: dict[str, Any] | None = None
    cursor: dict[str, Any] | None = None
    render_distance: int = 8
    age: int = 0
    time_of_day: int = 1000
    light: tuple[int, int] = (15, 0)
    biome: str = "minecraft:plains"
    bossbars: list[dict[str, Any]] = field(default_factory=list)
    sounds: list[dict[str, Any]] = field(default_factory=list)  # with "tick"
    chat: list[dict[str, Any]] = field(default_factory=list)  # with "tick"
    spawners: list[tuple[int, int, int]] = field(default_factory=list)
    server_f3: dict[str, Any] | None = None  # optional server-side provider (spawn-cap line)
    y_range: tuple[int, int] = (0, 255)  # replaced by the session's world bounds at hello

    def block(self, x: int, y: int, z: int) -> str | None:
        if y < self.y_range[0] or y > self.y_range[1]:
            return "air"
        if abs(x) > self.loaded_half_extent or abs(z) > self.loaded_half_extent:
            return None
        return self.blocks.get((x, y, z), "air")

    def classify(self, x: int, y: int, z: int) -> Cell | None:
        n = self.block(x, y, z)
        if n is None:
            return None
        if n in PASS_NAMES:
            return Cell(PASS, n)
        if n in MARK_NAMES:
            return Cell(MARK, n)
        return Cell(STOP, n)

    @classmethod
    def flat(cls, half: int = 24, floor_y: int = 63) -> "FakeWorldState":
        w = cls()
        for x in range(-half, half + 1):
            for z in range(-half, half + 1):
                w.blocks[(x, floor_y, z)] = "stone"
        return w


def default_world() -> FakeWorldState:
    """Floor at y 63, a wall hiding a zombie, a visible cow, a lava pool, a spawner and a chest."""
    w = FakeWorldState.flat()
    for x in range(-2, 3):
        for y in range(64, 67):
            w.blocks[(x, y, -6)] = "stone"
    w.blocks[(4, 63, -3)] = "lava"
    w.blocks[(5, 63, -3)] = "lava"
    w.blocks[(-6, 64, -10)] = "spawner"
    w.spawners.append((-6, 64, -10))
    w.blocks[(3, 64, 2)] = "chest"
    w.entities = [
        FakeEntity(2, "zombie", (0.5, 64.0, -9.5)),
        FakeEntity(3, "cow", (-3.5, 64.0, -4.5), width=0.9, height=1.4),
    ]
    w.inventory[36] = {"item": "minecraft:cobblestone", "count": 32}
    w.inventory[37] = {"item": "minecraft:stone_pickaxe", "count": 1}
    return w


class FakeBridge:
    """In-process bridge (see module docstring)."""

    def __init__(
        self,
        world: FakeWorldState | None = None,
        *,
        allow_full: bool = False,
        allow_commands: bool = False,
        supports_freeze: bool = True,
        spawned: bool = True,
    ) -> None:
        self.world = world or default_world()
        self.allow_full = allow_full
        self.allow_commands = allow_commands
        self.supports_freeze = supports_freeze
        self.spawned = spawned
        self.session: dict[str, Any] | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.log: list[tuple[Any, ...]] = []
        self.leak_privileged = False
        self.streaming = False
        self.stream_every = 1
        self.f3_open = True
        self.hitboxes = False
        self.pie_open = False
        self.pie_path = ["root"]
        self.inventory_open = False
        self.recipe_book_open = False
        self.frozen = False
        self.freeze_fails = False
        self.pause_variant: str | None = None
        self.held_buttons: dict[str, bool] = {"attack": False, "use": False}
        self._held_ticks: dict[str, int] = {"attack": 0, "use": 0}
        self.frame_eyes: set[tuple[int, int, int]] = set()
        self.seq = 0
        self.last_attack_tick: int | None = None
        self.death: dict[str, Any] = {"dead": False, "message": None, "translate": None, "args": []}
        self._out: asyncio.Queue[str | None] | None = None
        self._fail: dict[str, tuple[int, str]] = {}

    # -- MemoryServer ----------------------------------------------------------------------------------
    def attach(self, emit: "asyncio.Queue[str | None]") -> None:
        self._out = emit

    def detach(self) -> None:
        self._out = None
        self.session = None
        self.streaming = False

    async def handle(self, text: str) -> None:
        msg = json.loads(text)
        method = msg.get("method")
        params = msg.get("params") or {}
        self.calls.append((method, params))
        try:
            if method in self._fail:
                code, message = self._fail.pop(method)
                raise FakeRpcError(code, message)
            handler = getattr(self, f"rpc_{method}", None)
            if handler is None:
                raise FakeRpcError(RpcErrorCode.METHOD_NOT_FOUND, f"method not found: {method}")
            result = handler(params)
            if self.streaming and method not in _NO_PUSH:
                self.push_snapshot()  # the real bridge streams the changed state within a tick
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg.get("id"), "result": result}
        except FakeRpcError as exc:
            reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": int(exc.code), "message": str(exc)}}
        self._send(reply)

    def _send(self, obj: dict[str, Any]) -> None:
        if self._out is not None:
            self._out.put_nowait(json.dumps(obj))

    # -- test controls ---------------------------------------------------------------------------------
    def fail_next(self, method: str, code: int, message: str = "injected failure") -> None:
        self._fail[method] = (code, message)

    def drop_connection(self) -> None:
        if self._out is not None:
            self._out.put_nowait(None)
            self._out = None

    def advance(self, ticks: int) -> None:
        """Advance simulated time, streaming snapshots like the real bridge."""
        for _ in range(ticks):
            if not self.frozen:
                self.world.age += 1
                self.world.time_of_day += 1
                self._physics()
                self._held_button_tick()
            if self.streaming and self.session is not None and self.world.age % self.stream_every == 0:
                self.push_snapshot()

    def push_snapshot(self) -> None:
        if self.session is not None:
            self._send({"jsonrpc": "2.0", "method": "snapshot", "params": self.snapshot()})

    def hear(self, name: str, pos: tuple[float, float, float], **extra: Any) -> None:
        self.world.sounds.append({"name": name, "sound_id": None, "category": extra.get("category", "hostile"), "pos": pos,
                                  "volume": extra.get("volume", 1.0), "pitch": extra.get("pitch", 1.0), "tick": self.world.age})

    def say(self, text: str, kind: str = "system", translate: str | None = None, args: list[str] | None = None) -> None:
        self.world.chat.append({"text": text, "kind": kind, "translate": translate, "args": args or [], "tick": self.world.age})
        if translate and translate.startswith("death."):
            self.death = {"dead": True, "message": text, "translate": translate, "args": args or []}

    def kill(self, text: str = "rsg_agent tried to swim in lava", translate: str = "death.attack.lava") -> None:
        self.world.dead = True
        self.world.health = 0.0
        self.say(text, "system", translate, ["rsg_agent"])

    # -- toy physics -------------------------------------------------------------------------------------
    def _eye(self) -> tuple[float, float, float]:
        cfg = self.session["config"] if self.session else None
        sneaking = self.world.controls.get("sneak", False)
        h = (cfg["player"]["eye_height_sneaking"] if sneaking else cfg["player"]["eye_height"]) if cfg else 1.62
        x, y, z = self.world.pos
        return (x, y + h, z)

    def _physics(self) -> None:
        w = self.world
        if w.dead:
            return
        f = (1 if w.controls.get("forward") else 0) - (1 if w.controls.get("back") else 0)
        s = (1 if w.controls.get("right") else 0) - (1 if w.controls.get("left") else 0)
        if f or s:
            dx = (-math.sin(w.yaw) * f + math.cos(w.yaw) * s) * TOY_WALK_PER_TICK
            dz = (-math.cos(w.yaw) * f - math.sin(w.yaw) * s) * TOY_WALK_PER_TICK
            nx, nz = w.pos[0] + dx, w.pos[2] + dz
            cell = w.classify(math.floor(nx), math.floor(w.pos[1]), math.floor(nz))
            if cell is not None and cell.kind != STOP:
                w.pos = (nx, w.pos[1], nz)

    def _held_button_tick(self) -> None:
        """Toy held buttons: a held attack breaks the crosshair block every TOY_DIG_TICKS ticks; a held
        use repeats at the session's item-use cooldown."""
        if self.session is None:
            return
        player = self.session["config"]["player"]
        if self.held_buttons["attack"]:
            self._held_ticks["attack"] += 1
            if self._held_ticks["attack"] >= TOY_DIG_TICKS:
                self._held_ticks["attack"] = 0
                hit = self._crosshair_block(player["block_reach"])
                if hit is not None:
                    self.world.blocks.pop((hit.x, hit.y, hit.z), None)
                    self.log.append(("dug", (hit.x, hit.y, hit.z)))
        if self.held_buttons["use"]:
            self._held_ticks["use"] += 1
            if self._held_ticks["use"] >= int(player["use_repeat_ticks"]):
                self._held_ticks["use"] = 0
                self.log.append(("use_repeat",))

    def _crosshair_block(self, reach: float) -> Any:
        r = raycast(self._eye(), view_direction(self.world.yaw, self.world.pitch), reach, self.world.classify)
        return r.hit

    # -- snapshot -----------------------------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        assert self.session is not None
        cfg = self.session["config"]
        self.seq += 1
        w = self.world
        cam = cfg["camera"]
        base: dict[str, Any] = {
            "v": PROTOCOL_VERSION,
            "seq": self.seq,
            "tick": w.age if self.spawned else None,
            "server_tick": w.age if self.spawned else None,
            "frozen": self.frozen,
            "mode": self.session["mode"],
            "spawned": self.spawned,
            "camera": {"fov_deg": cam["fov_deg"], "width": cam["width"], "height": cam["height"]},
            "hitboxes": self.hitboxes,
            "privileged": None,
        }
        if not self.spawned:
            return {**base, "entities": [], "blocks": [], "void_rays": [], "sounds": [], "chat": [], "bossbars": []}
        eye = self._eye()
        b = camera_basis(w.yaw, w.pitch)
        tan = frustum_tangents(cam["fov_deg"], cam["width"] / cam["height"])
        rb, rs = cfg["render"]["entity_base"], cfg["render"]["entity_scaling"]
        entities = []
        rendered = 0
        for e in w.entities:
            box = entity_box(e.pos, e.width, e.height)
            if within_entity_render_distance(eye, e.pos, e.width, e.height, rb, rs) and box_in_frustum(eye, b, box, tan):
                rendered += 1
            vis = entity_visibility(eye, b, tan, e.pos, e.width, e.height, rb, rs, w.classify)
            if vis.visible_fraction > 0:
                entities.append(self._wire_entity(e, vis.visible_fraction))
        los = cfg["los"]
        surf = visible_surface(
            eye, b, tan, w.classify, grid_w=los["grid_w"], grid_h=los["grid_h"],
            max_dist=min(los["max_dist"], w.render_distance * 16), budget=los["budget"], min_y=w.y_range[0],
        )
        f3: dict[str, Any] = {"open": False}
        if self.f3_open:
            tb, tf = self._targeted(eye, cfg["f3"]["targeted_range"])
            sp = w.server_f3 or {}
            ld = sp.get("local_difficulty")
            f3 = {
                "open": True,
                "entities_rendered": rendered,
                "entities_loaded": len(w.entities) + 1,
                "render_distance": w.render_distance,
                "mob_counts": sp.get("mob_counts"),
                "spawn_chunks": sp.get("spawn_chunks"),
                "light_client": max(w.light),
                "light_sky": w.light[0],
                "light_block": w.light[1],
                "biome": w.biome,
                "local_difficulty": ld,
                "day": w.time_of_day // cfg["f3"]["day_ticks"] if ld is not None else None,
                "targeted_block": tb,
                "targeted_fluid": tf,
            }
        pie = None
        if self.pie_open and self.f3_open:
            pie = {"open": True, "path": list(self.pie_path), "entries": [{"name": n, "index": i + 1} for i, n in enumerate(self._pie_children())]}
        screen = self._screen()
        inv_screen = screen["type"] == "inventory"
        now = w.age
        snap = {
            **base,
            "dimension": w.dimension,
            "player": {
                "pos": list(w.pos),
                "vel": [0.0, 0.0, 0.0],
                "yaw": w.yaw,
                "pitch": w.pitch,
                "on_ground": True,
                "eye_height": eye[1] - w.pos[1],
                "sneaking": bool(w.controls.get("sneak")),
                "sprinting": bool(w.controls.get("sprint")),
                "health": w.health,
                "absorption": w.absorption,
                "food": w.food,
                "air_ticks": w.air_ticks,
                "armor": w.armor,
                "xp_level": w.xp_level,
                "selected_slot": w.selected_slot,
                "on_fire": w.on_fire,
                "eye_in_lava": w.block(*(math.floor(c) for c in eye)) == "lava",
                "eye_in_water": w.block(*(math.floor(c) for c in eye)) == "water",
                "vehicle": w.vehicle,
                "effects": [
                    {"id": e["id"], "amplifier": e["amplifier"] if inv_screen else None, "duration_ticks": e["duration_ticks"] if inv_screen else None}
                    for e in w.effects
                ],
                "attack_ticks_since": None if self.last_attack_tick is None else now - self.last_attack_tick,
                "attack_speed": w.attack_speed,
                "dead": w.dead,
            },
            "hotbar": w.inventory[36:45],
            "offhand": w.inventory[45],
            "screen": screen,
            "f3": f3,
            "entities": entities,
            "blocks": [{"pos": list(s.pos), "name": s.name, "face": s.face, "distance": s.distance} for s in surf.blocks],
            "void_rays": [{"dir": list(d), "distance": dist} for d, dist in surf.void_rays[: los["max_void_rays"]]],
            "sounds": [
                {k: v for k, v in s.items() if k != "tick"} | {"age_ticks": now - s["tick"]}
                for s in w.sounds
                if now - s["tick"] <= cfg["windows"]["sound_ticks"]
            ],
            "chat": [
                {k: v for k, v in c.items() if k != "tick"} | {"age_ticks": now - c["tick"]}
                for c in w.chat
                if now - c["tick"] <= cfg["windows"]["chat_ticks"]
            ],
            "bossbars": list(w.bossbars),
            "death": dict(self.death),
            "pie": pie,
        }
        if self.session["mode"] == "full" or self.leak_privileged:
            snap["privileged"] = {
                "saturation": w.saturation,
                "entities": [self._wire_entity(e, 1.0) for e in w.entities],
                "inventory": list(w.inventory),
                "world_age": w.age,
            }
        return snap

    def _wire_entity(self, e: FakeEntity, fraction: float) -> dict[str, Any]:
        return {"id": e.id, "name": e.name, "kind": e.kind, "pos": list(e.pos), "vel": list(e.vel), "yaw": 0.0, "pitch": 0.0,
                "width": e.width, "height": e.height, "item": e.item, "tags": list(e.tags), "visible_fraction": fraction}

    def _targeted(self, eye: tuple[float, float, float], rng: float) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        w = self.world
        d = view_direction(w.yaw, w.pitch)

        def blk(x: int, y: int, z: int) -> Cell | None:
            n = w.block(x, y, z)
            return None if n is None else Cell(PASS if n in NO_OUTLINE else STOP, n)

        def fl(x: int, y: int, z: int) -> Cell | None:
            n = w.block(x, y, z)
            if n is None:
                return None
            if n in FLUIDS:
                return Cell(STOP, n)
            return Cell(PASS if n in NO_OUTLINE else STOP, "__solid__")

        hb = raycast(eye, d, rng, blk).hit
        hf = raycast(eye, d, rng, fl).hit
        tb = {"pos": [hb.x, hb.y, hb.z], "name": f"minecraft:{hb.name}"} if hb else None
        tf = {"pos": [hf.x, hf.y, hf.z], "name": f"minecraft:{hf.name}"} if hf and hf.name != "__solid__" else None
        return tb, tf

    def _ticking_types(self) -> set[str]:
        """Ticking block-entity types in every loaded chunk (wherever the camera faces)."""
        types = {"mob_spawner"} if any(self.world.block(*p) == "spawner" for p in self.world.spawners) else set()
        for pos, name in self.world.blocks.items():
            if name in TICKING_TYPES and self.world.block(*pos) is not None:
                types.add(TICKING_TYPES[name])
        return types

    def _pie_children(self) -> list[str]:
        key = ".".join(self.pie_path)
        if key == "root.tick.level.entities":
            return ["regular", "blockEntities"] if self._ticking_types() else ["regular"]
        if key == "root.tick.level.entities.blockEntities":
            return sorted(self._ticking_types())
        return list(PIE_TREE.get(key, []))

    def _screen(self) -> dict[str, Any]:
        bare = {"title": None, "slots": None, "cursor": None, "recipe_book_open": None}
        if self.world.dead:
            return {"type": "death", **bare}
        if self.frozen:
            return {"type": "pause_f3esc" if self.pause_variant == "f3_esc" else "pause_menu", **bare}
        if self.world.window is not None:
            win = self.world.window
            return {"type": "chest_small", "title": win["title"], "slots": {str(i): s for i, s in enumerate(win["slots"])},
                    "cursor": win.get("cursor"), "recipe_book_open": None}
        if self.inventory_open:
            return {"type": "inventory", "title": None, "slots": {str(i): s for i, s in enumerate(self.world.inventory)},
                    "cursor": self.world.cursor, "recipe_book_open": self.recipe_book_open}
        return {"type": "in_game", **bare}

    # -- RPC handlers ------------------------------------------------------------------------------------
    def _need_session(self) -> None:
        if self.session is None:
            raise FakeRpcError(RpcErrorCode.INVALID_REQUEST, "call hello first")

    def _need_running(self) -> None:
        self._need_session()
        if not self.spawned:
            raise FakeRpcError(RpcErrorCode.NOT_READY, "bot has not spawned yet")
        if self.frozen:
            raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "world is frozen (paused)")

    def rpc_hello(self, p: dict[str, Any]) -> dict[str, Any]:
        if p.get("protocol") != PROTOCOL_VERSION:
            raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, "protocol mismatch")
        if p.get("mode") not in ("los", "full"):
            raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, "mode must be 'los' or 'full'")
        if p["mode"] == "full" and not self.allow_full:
            raise FakeRpcError(RpcErrorCode.FORBIDDEN, "full snapshots need --allow-full")
        cfg = p.get("config")
        for section in REQUIRED_SECTIONS:
            if not isinstance(cfg, dict) or section not in cfg:
                raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, f"config.{section} missing")
        self.session = {"mode": p["mode"], "config": cfg}
        self.world.y_range = (int(cfg["world"]["min_y"]), int(cfg["world"]["max_y"]))
        self.f3_open = bool(cfg["f3"]["open"])
        return {"protocol": PROTOCOL_VERSION, "bridge_version": "fake", "world": "fake", "game_version": "1.16.1",
                "mineflayer_version": None, "mode": p["mode"], "spawned": self.spawned,
                "freeze_supported": self.supports_freeze, "frozen": self.frozen, "username": "rsg_agent"}

    def rpc_status(self, p: dict[str, Any]) -> dict[str, Any]:
        return {"spawned": self.spawned, "frozen": self.frozen, "freeze_lost": False,
                "tick": self.world.age if self.spawned else None, "session": self.session["mode"] if self.session else None}

    def rpc_subscribe(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_session()
        rate = float(p.get("rate_hz", 20))
        self.stream_every = max(1, round(20 / rate))
        self.streaming = True  # like BridgeCore: the stream starts with the next tick, not this reply
        return {"ok": True, "every_ticks": self.stream_every}

    def rpc_unsubscribe(self, p: dict[str, Any]) -> dict[str, Any]:
        self.streaming = False
        return {"ok": True}

    def rpc_snapshot(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_session()
        return self.snapshot()

    def rpc_look(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        w = self.world
        yaw, pitch = float(p["yaw"]), float(p["pitch"])
        if p.get("mode", "abs") == "rel":
            yaw, pitch = w.yaw + yaw, w.pitch + pitch
        yaw = (yaw + math.pi) % (2 * math.pi) - math.pi
        pitch = max(-math.pi / 2, min(math.pi / 2, pitch))
        step = math.radians(self.session["config"]["smoothing"]["max_deg_per_tick"]) if self.session else 0.2
        err = max(abs((yaw - w.yaw + math.pi) % (2 * math.pi) - math.pi), abs(pitch - w.pitch))
        ticks = 1 if p.get("smooth") is False else max(1, math.ceil(err / step))
        y0, p0 = w.yaw, w.pitch
        dy = (yaw - y0 + math.pi) % (2 * math.pi) - math.pi
        for k in range(1, ticks + 1):  # toy slew: linear per tick (the bridge uses a velocity/accel profile)
            w.yaw = (y0 + dy * k / ticks + math.pi) % (2 * math.pi) - math.pi
            w.pitch = p0 + (pitch - p0) * k / ticks
            self.advance(1)
        w.yaw, w.pitch = yaw, pitch
        return {"ticks": ticks, "settled": True, "yaw": yaw, "pitch": pitch}

    def _controls(self, c: Any) -> dict[str, bool]:
        if not isinstance(c, dict) or any(k not in CONTROL_NAMES for k in c):
            raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, "bad controls")
        return {k: bool(v) for k, v in c.items()}

    def rpc_set_controls(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        self.world.controls = self._controls(p.get("controls"))
        buttons = p.get("buttons")
        if buttons is not None:
            if not isinstance(buttons, dict) or any(k not in ("attack", "use") for k in buttons):
                raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, "bad buttons")
            for kind in ("attack", "use"):
                want = bool(buttons.get(kind))
                if want and not self.held_buttons[kind]:
                    self._held_ticks[kind] = 0
                    self.log.append(("press", kind))
                if not want and self.held_buttons[kind]:
                    self.log.append(("release", kind))
                self.held_buttons[kind] = want
        return {"ok": True, "buttons": dict(self.held_buttons), "pressed": {}}

    def rpc_move(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        ticks = int(p["ticks"])
        if ticks < 1:
            raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, "ticks must be positive")
        self.world.controls = self._controls(p.get("controls"))
        self.advance(ticks)
        self.world.controls = {}
        return {"ticks": ticks, "superseded": False}

    def rpc_attack(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        ticks = int(p.get("hold_ticks", 1))
        reach = self.session["config"]["player"]["block_reach"] if self.session else 4.5
        hit = self._crosshair_block(reach)
        self.last_attack_tick = self.world.age
        self.advance(ticks)
        if hit is None:
            return {"ticks": ticks, "superseded": False, "target": "none"}
        if ticks >= TOY_DIG_TICKS:
            self.world.blocks.pop((hit.x, hit.y, hit.z), None)
            self.log.append(("dug", (hit.x, hit.y, hit.z)))
        return {"ticks": ticks, "superseded": False, "target": "block", "block": [hit.x, hit.y, hit.z]}

    def rpc_use(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        ticks = int(p.get("hold_ticks", 1))
        reach = self.session["config"]["player"]["block_reach"] if self.session else 4.5
        hit = self._crosshair_block(reach)
        held = self.world.inventory[36 + self.world.selected_slot]
        action = "none"
        if hit is not None and hit.name in CHEST_WINDOWS and not (self.world.controls.get("sneak") and held is not None):
            wtype, size = CHEST_WINDOWS[hit.name]
            self.world.window = {"type": wtype, "title": "Chest", "slots": [None] * size + self.world.inventory[9:45], "cursor": None}
            action = "activate_block"
        elif hit is not None and held is not None and held["item"] in TOY_BLOCK_ITEMS:
            action = "place"
            self.log.append(("place", (hit.x, hit.y, hit.z), hit.face))
        elif (
            hit is not None and held is not None and held["item"] == "minecraft:ender_eye"
            and hit.name == "end_portal_frame" and (hit.x, hit.y, hit.z) not in self.frame_eyes
        ):
            action = "use_on_block"
            self.frame_eyes.add((hit.x, hit.y, hit.z))
            self.log.append(("use_on_block", held["item"], (hit.x, hit.y, hit.z)))
        elif held is not None:
            action = "use_item"
            self.log.append(("use_item", held["item"]))
        self.advance(ticks)
        return {"ticks": ticks, "superseded": False, "target": "block" if hit else "none", "action": action}

    def rpc_select_slot(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        slot = p.get("slot")
        if not isinstance(slot, int) or not 0 <= slot <= 8:
            raise FakeRpcError(RpcErrorCode.INVALID_PARAMS, "slot must be 0..8")
        self.world.selected_slot = slot
        self.last_attack_tick = self.world.age
        return {"ok": True}

    def rpc_drop(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        self.log.append(("drop", bool(p.get("stack"))))
        return {"ok": True}

    def rpc_swap_offhand(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        inv = self.world.inventory
        i = 36 + self.world.selected_slot
        inv[i], inv[45] = inv[45], inv[i]
        return {"ok": True}

    def rpc_open_inventory(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        self.inventory_open = True
        return {"ok": True}

    def rpc_close_screen(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        had = self.inventory_open or self.world.window is not None
        self.inventory_open = False
        self.world.window = None
        return {"ok": True, "closed": had}

    def rpc_window_click(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        if not self.inventory_open and self.world.window is None:
            raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "no container or inventory screen is open")
        path_ticks = int(p.get("path_ticks", 0))
        self.advance(path_ticks)
        self.log.append(("click", p["slot"], p.get("button", "left"), bool(p.get("shift"))))
        return {"ok": True, "ticks": path_ticks}

    def rpc_click_widget(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_session()
        widget = p.get("widget")
        if widget in DENIED_WIDGETS:
            raise FakeRpcError(RpcErrorCode.FORBIDDEN, f"widget {widget} is denied")
        if widget == "death.respawn":
            if not self.world.dead:
                raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "not on the death screen")
            self.world.dead = False
            self.world.health = 20.0
            self.death = {"dead": False, "message": None, "translate": None, "args": []}
            return {"ok": True}
        if widget == "inventory.recipe_book_toggle":
            self.recipe_book_open = not self.recipe_book_open
            return {"ok": True, "recipe_book_open": self.recipe_book_open}
        raise FakeRpcError(RpcErrorCode.ACTION_FAILED, f"widget {widget} not supported")

    def rpc_craft(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        if not self.recipe_book_open:
            raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "the recipe book is not open")
        n = 1 if p.get("all") else int(p.get("count", 1))
        for _ in range(n):
            self.log.append(("craft_request", p.get("item"), bool(p.get("all"))))
        return {"ok": True, "requests": n, "crafted": None}

    def rpc_chord(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_session()
        chord = p.get("chord")
        if chord in DENIED_CHORDS:
            raise FakeRpcError(RpcErrorCode.FORBIDDEN, f"chord {chord} is not allowed")
        if self.frozen:
            raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "world is frozen (paused)")
        if isinstance(chord, str) and chord.startswith("pie+"):
            if not (self.pie_open and self.f3_open):
                raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "the pie chart is not open")
            digit = int(chord[4:])
            if digit == 0:
                if len(self.pie_path) > 1:
                    self.pie_path.pop()
            else:
                children = self._pie_children()
                if 0 < digit <= len(children):
                    self.pie_path.append(children[digit - 1])
            return {"ok": True, "pie_path": list(self.pie_path)}
        if chord == "f3":
            self.f3_open = not self.f3_open
            return {"ok": True, "f3_open": self.f3_open}
        if chord == "f3+b":
            self.hitboxes = not self.hitboxes
            return {"ok": True, "hitboxes": self.hitboxes}
        if chord == "shift+f3":
            self.pie_open = not self.pie_open
            self.pie_path = ["root"]
            return {"ok": True, "pie_open": self.pie_open}
        if chord in ("f3+f", "f3+shift+f"):
            world_cfg = self.session["config"]["world"] if self.session else {"render_distance_min": 2, "render_distance_max": 32}
            want = self.world.render_distance + (1 if chord == "f3+f" else -1)
            self.world.render_distance = max(world_cfg["render_distance_min"], min(world_cfg["render_distance_max"], want))
            return {"ok": True, "render_distance": self.world.render_distance}
        if chord in ("f3+g", "f3+h", "f3+d"):
            return {"ok": True}
        raise FakeRpcError(RpcErrorCode.ACTION_FAILED, f"chord {chord} is not supported")

    def rpc_release_all(self, p: dict[str, Any]) -> dict[str, Any]:
        self.world.controls = {}
        self.held_buttons = {"attack": False, "use": False}
        return {"ok": True}

    def rpc_wait_ticks(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_running()
        ticks = int(p["ticks"])
        self.advance(ticks)
        return {"ok": True, "ticks": ticks}

    def rpc_freeze(self, p: dict[str, Any]) -> dict[str, Any]:
        self._need_session()
        if not self.supports_freeze:
            raise FakeRpcError(RpcErrorCode.NOT_CONFIGURED, "tick freeze needs Carpet, RCON and --allow-freeze")
        want = bool(p["frozen"])
        if want and self.freeze_fails:
            raise FakeRpcError(RpcErrorCode.ACTION_FAILED, "the server did not confirm the freeze (status false)")
        self.frozen = want
        self.pause_variant = p.get("variant", "esc_menu") if self.frozen else None
        if self.frozen:
            self.world.controls = {}
            self.held_buttons = {"attack": False, "use": False}
        return {"ok": True, "frozen": self.frozen}

    def rpc_mirror_attach(self, p: dict[str, Any]) -> dict[str, Any]:
        if not self.allow_commands:
            raise FakeRpcError(RpcErrorCode.NOT_CONFIGURED, "mirror attach needs --allow-commands")
        self.log.append(("spectate", p.get("player")))
        return {"ok": True}
