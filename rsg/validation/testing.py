"""Test doubles for the validation world (never used at run time).

* :class:`FakeServer` -- a small in-memory interpreter for the 1.16.1 commands the harness sends
  (``tp``, ``summon``, ``setblock``/``fill``, ``data get``, ``execute if``, ``scoreboard``,
  ``locate``, ``effect``, ``gamerule``, ``time`` ...) with English 1.16.1 feedback text. It knows
  no game mechanics: tests script them with hooks (``on_summon``, ``on_use``, ``on_attack``,
  ``after``, ``every_tick``), so a test states exactly which world it assumes.
* :class:`MemoryRcon` -- an :class:`~rsg.validation.rcon.RconTransport` speaking the real RCON
  wire format to a :class:`FakeServer`, so the production :class:`~rsg.validation.rcon.RconClient`
  and :class:`~rsg.validation.rcon_driver.RconBridgeDriver` are exercised end to end.
* :class:`FakeActuator` / :func:`fake_subject_body` -- a subject body whose look/use/attack calls
  reach the fake server's hooks.
* :class:`FakeServerController` -- world rotation for the fake server.
* :class:`ScriptedSubject` -- a :class:`~rsg.validation.trials.SubjectAgent` running a callable.
* :func:`validator_tokens` -- the VALIDATION ruleset and its tokens.
"""

from __future__ import annotations

import asyncio
import math
import random
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from rsg.core.body import ComposedBody, LookMode, PrimitiveResult
from rsg.core.clock import GameClock
from rsg.core.ruleset import CapabilityToken, Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.core.testing import RecordingActuator, make_composed_body

from .rcon import TYPE_AUTH_RESPONSE, TYPE_COMMAND, TYPE_LOGIN, TYPE_RESPONSE, decode_packet, encode_packet
from rsg.core.version import GAME_VERSION

from .results import WorldInfo
from .trials import AttemptContext, AttemptReport

DIMS = ("minecraft:overworld", "minecraft:the_nether", "minecraft:the_end")


def validator_tokens(*channels: Channel, install: bool = True) -> tuple[Ruleset, tuple[CapabilityToken, ...]]:
    """The VALIDATION / VALIDATOR ruleset and tokens (default: FACT_WRITE, RCON, COMMANDS)."""
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    if install:
        install_ruleset(rs)
    chans = channels or (Channel.FACT_WRITE, Channel.RCON, Channel.COMMANDS)
    return rs, tuple(rs.require(c) for c in chans)


# --- a tiny SNBT reader ------------------------------------------------------------------------------------------

_NUM = re.compile(r"^-?\d+(\.\d+)?([eE]-?\d+)?[bBsSlLfFdD]?$")


def parse_snbt(text: str) -> Any:
    """Parse the SNBT subset the harness writes (compounds, lists, strings, numbers, booleans)."""
    s = text.strip()
    pos = 0

    def ws() -> None:
        nonlocal pos
        while pos < len(s) and s[pos].isspace():
            pos += 1

    def value() -> Any:
        nonlocal pos
        ws()
        c = s[pos]
        if c == "{":
            pos += 1
            out: dict[str, Any] = {}
            ws()
            if s[pos] == "}":
                pos += 1
                return out
            while True:
                ws()
                m = re.match(r'"([^"]*)"|([A-Za-z0-9_.+-]+)', s[pos:])
                assert m, f"bad key at {s[pos:]!r}"
                key = m.group(1) if m.group(1) is not None else m.group(2)
                pos += m.end()
                ws()
                assert s[pos] == ":"
                pos += 1
                out[key] = value()
                ws()
                if s[pos] == ",":
                    pos += 1
                    continue
                assert s[pos] == "}", s[pos:]
                pos += 1
                return out
        if c == "[":
            pos += 1
            items: list[Any] = []
            ws()
            if s[pos : pos + 2] in ("I;", "L;", "B;"):
                pos += 2
            ws()
            if s[pos] == "]":
                pos += 1
                return items
            while True:
                items.append(value())
                ws()
                if s[pos] == ",":
                    pos += 1
                    continue
                assert s[pos] == "]"
                pos += 1
                return items
        if c in "\"'":
            q = c
            pos += 1
            buf = []
            while s[pos] != q:
                if s[pos] == "\\":
                    pos += 1
                buf.append(s[pos])
                pos += 1
            pos += 1
            return "".join(buf)
        m = re.match(r"[A-Za-z0-9_.+:-]+", s[pos:])
        assert m, f"bad value at {s[pos:]!r}"
        tok = m.group(0)
        pos += m.end()
        if tok in ("true", "false"):
            return tok == "true"
        if _NUM.match(tok):
            suffix = tok[-1] if tok[-1].isalpha() else ""
            core = tok[:-1] if suffix else tok
            if suffix in ("b", "B") and core in ("0", "1"):
                return core == "1"
            return float(core) if ("." in core or suffix in ("f", "F", "d", "D") or "e" in core.lower()) else int(core)
        return tok

    v = value()
    return v


def _split_top(text: str, sep: str = ",") -> list[str]:
    out, depth, cur = [], 0, []
    quote = None
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        if ch == sep and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return out


def _subset(want: Any, have: Any) -> bool:
    if isinstance(want, dict):
        return isinstance(have, dict) and all(k in have and _subset(v, have[k]) for k, v in want.items())
    if isinstance(want, list):
        return isinstance(have, list) and all(any(_subset(w, h) for h in have) for w in want)
    return want == have


def _fmt(v: float) -> str:
    return f"{v:.1f}" if float(v).is_integer() else f"{v}"


# --- the fake world ------------------------------------------------------------------------------------------------


@dataclass
class FakePlayer:
    name: str
    pos: list[float] = field(default_factory=lambda: [0.5, 64.0, 0.5])
    dim: str = "minecraft:overworld"
    health: float = 20.0
    max_health: float = 20.0
    food: int = 20
    spawn: tuple[int, int, int] | None = None
    sleeping: bool = False
    yaw: float = 0.0
    pitch: float = 0.0
    inventory: Counter[str] = field(default_factory=Counter)
    effects: set[str] = field(default_factory=set)
    advancements: set[str] = field(default_factory=set)
    mode: str = "survival"
    vehicle: int | None = None  # entity id of the vehicle the player rides (written as RootVehicle, as 1.16.1 does)
    fire: int = -20  # the Fire timer (> 0 while burning)


@dataclass
class FakeEntity:
    id: int
    type: str
    pos: list[float]
    dim: str
    nbt: dict[str, Any] = field(default_factory=dict)
    tags: set[str] = field(default_factory=set)


Hook = Callable[["FakeServer", Any], Any]


class FakeServer:
    """In-memory command interpreter. Mechanics are scripted by tests through hooks."""

    def __init__(self, *, player: str = "rsg_agent", seed: int = 1161, password: str = "pw") -> None:
        self.password = password
        self.seed = seed
        self.player = FakePlayer(player)
        self.gametime = 1000
        self.daytime = 1000
        self.difficulty = "easy"
        self.rules: dict[str, str] = {"doDaylightCycle": "true", "doMobSpawning": "true", "naturalRegeneration": "true", "keepInventory": "false"}
        self.blocks: dict[tuple[str, int, int, int], str] = {}
        self.block_states: dict[tuple[str, int, int, int], dict[str, str]] = {}
        self.block_nbt: dict[tuple[str, int, int, int], dict[str, Any]] = {}
        self.entities: list[FakeEntity] = []
        self.scores: dict[tuple[str, str], int] = {}
        self.objectives: dict[str, str] = {}
        self.structures: dict[str, Callable[[tuple[float, float, float], str], tuple[int, int] | None]] = {}
        self.log: list[str] = []
        self._ids = 1
        self._scheduled: list[tuple[int, Callable[[FakeServer], None]]] = []
        self._tick_hooks: list[Callable[[FakeServer, int], None]] = []
        self._summon_hooks: dict[str, list[Hook]] = {}
        self._command_hooks: list[tuple[re.Pattern[str], Callable[[FakeServer, re.Match[str]], str | None]]] = []
        self.on_use: Callable[[FakeServer], None] | None = None
        self.on_attack: Callable[[FakeServer], None] | None = None

    # -- scripting -------------------------------------------------------------------------------------------
    def on_summon(self, entity_type: str, fn: Hook) -> None:
        self._summon_hooks.setdefault(self._ns(entity_type), []).append(fn)

    def on_command(self, pattern: str, fn: Callable[["FakeServer", re.Match[str]], str | None]) -> None:
        self._command_hooks.append((re.compile(pattern), fn))

    def after(self, ticks: int, fn: Callable[["FakeServer"], None]) -> None:
        self._scheduled.append((self.gametime + ticks, fn))

    def every_tick(self, fn: Callable[["FakeServer", int], None]) -> None:
        self._tick_hooks.append(fn)

    def damage(self, amount: float) -> None:
        """Hurt the subject (also counted by the damage-taken statistic, in tenths)."""
        if amount <= 0:
            return
        p = self.player
        p.health = max(0.0, p.health - amount)
        for (obj, who), v in list(self.scores.items()):
            if who == p.name and self.objectives.get(obj) == "minecraft.custom:minecraft.damage_taken":
                self.scores[(obj, who)] = v + int(round(amount * 10))
        if p.health <= 0:
            self.kill_player()

    def kill_player(self) -> None:
        p = self.player
        for (obj, who), v in list(self.scores.items()):
            if who == p.name and self.objectives.get(obj) == "deathCount":
                self.scores[(obj, who)] = v + 1
        for obj, crit in self.objectives.items():
            if crit == "deathCount" and (obj, p.name) not in self.scores:
                self.scores[(obj, p.name)] = 1
        p.inventory.clear()
        p.effects.clear()
        p.health = p.max_health
        p.sleeping = False
        if p.spawn is not None:
            p.pos = [p.spawn[0] + 0.5, float(p.spawn[1]), p.spawn[2] + 0.5]
        else:
            p.pos = [0.5, 64.0, 0.5]
        p.dim = "minecraft:overworld"

    def advance(self, ticks: int) -> None:
        for _ in range(int(ticks)):
            self.gametime += 1
            if self.rules.get("doDaylightCycle") == "true":
                self.daytime += 1
            if self.player.sleeping and self.daytime % 24000 < 12000:
                self.player.sleeping = False
            due = [x for x in self._scheduled if x[0] <= self.gametime]
            self._scheduled = [x for x in self._scheduled if x[0] > self.gametime]
            for _, fn in due:
                fn(self)
            for hook in list(self._tick_hooks):
                hook(self, self.gametime)

    async def sleep(self, seconds: float) -> None:
        """A sleep that advances the fake world (inject into RconBridgeDriver)."""
        self.advance(max(1, round(seconds * 20)))
        await asyncio.sleep(0)

    def monotonic(self) -> float:
        return self.gametime / 20.0

    def add_entity(self, entity_type: str, pos: list[float], dim: str = "minecraft:overworld", nbt: dict[str, Any] | None = None) -> FakeEntity:
        data = dict(nbt or {})
        e = FakeEntity(self._ids, self._ns(entity_type), [float(v) for v in pos], dim, data, set(data.get("Tags", [])))
        self._ids += 1
        self.entities.append(e)
        return e

    def block(self, x: int, y: int, z: int, dim: str = "minecraft:overworld") -> str:
        return self.blocks.get((dim, x, y, z), "minecraft:air")

    def set_block(self, x: int, y: int, z: int, block: str, dim: str = "minecraft:overworld") -> None:
        b = self._ns(block)
        base = re.split(r"[\[{]", b, maxsplit=1)[0]
        key = (dim, x, y, z)
        if base == "minecraft:air":
            self.blocks.pop(key, None)
            self.block_nbt.pop(key, None)
            self.block_states.pop(key, None)
        else:
            self.blocks[key] = base
            self.block_states[key] = self._states(b)
            if "{" in b:
                self.block_nbt[key] = parse_snbt(b[b.index("{") :])
            p = self.player
            if base == "minecraft:water" and dim == p.dim and (x, y, z) == tuple(math.floor(v) for v in p.pos):
                p.fire = -20  # water puts a burning player out

    @staticmethod
    def _states(block: str) -> dict[str, str]:
        m = re.search(r"\[([^\]]*)\]", block.split("{", 1)[0])
        if not m:
            return {}
        return dict(kv.split("=", 1) for kv in m.group(1).split(",") if "=" in kv)

    def block_matches(self, key: tuple[str, int, int, int], predicate: str) -> bool:
        """Whether the block at ``key`` matches a block predicate (``id`` or ``id[state=value,...]``)."""
        want = self._ns(predicate)
        base = re.split(r"[\[{]", want, maxsplit=1)[0]
        if self.blocks.get(key, "minecraft:air") != base:
            return False
        have = self.block_states.get(key, {})
        return all(have.get(k) == v for k, v in self._states(want).items())

    def new_world(self, seed: int) -> None:
        self.seed = seed
        self.blocks.clear()
        self.block_nbt.clear()
        self.block_states.clear()
        self.entities.clear()
        self.player.vehicle = None

    @staticmethod
    def _ns(name: str) -> str:
        head = re.split(r"[\[{]", name, maxsplit=1)[0]
        return name if ":" in head else f"minecraft:{name}"

    # -- selectors --------------------------------------------------------------------------------------------
    def _entity_matches(self, e: FakeEntity, filters: dict[str, str], ctx_dim: str | None, ctx_pos: tuple[float, float, float] | None) -> bool:
        for k, v in filters.items():
            if k == "type" and self._ns(v) != e.type:
                return False
            if k == "tag":
                if v.startswith("!"):
                    if v[1:] in e.tags:
                        return False
                elif v not in e.tags:
                    return False
            if k == "nbt":
                neg = v.startswith("!")
                hit = _subset(parse_snbt(v[1:] if neg else v), {**e.nbt, "Tags": sorted(e.tags)})
                if hit == neg:
                    return False
            if k == "scores":
                for pair in v.strip("{}").split(","):
                    if "=" not in pair:
                        continue
                    obj, want = pair.split("=", 1)
                    have = self.scores.get((obj.strip(), self.holder(e)))
                    if have is None:
                        return False
                    lo, sep, hi = want.partition("..")
                    if sep:
                        if (lo and have < int(lo)) or (hi and have > int(hi)):
                            return False
                    elif have != int(want):
                        return False
            if k == "distance" and ctx_pos is not None:
                d = math.dist(ctx_pos, e.pos)
                lo, _, hi = v.partition("..")
                if (lo and d < float(lo)) or (hi and d > float(hi)):
                    return False
        if ctx_dim is not None and e.dim != ctx_dim:
            return False
        if "dx" in filters or "dy" in filters or "dz" in filters:
            x0, y0, z0 = (float(filters.get(a, 0)) for a in ("x", "y", "z"))
            dx, dy, dz = (float(filters.get(a, 0)) for a in ("dx", "dy", "dz"))
            if not (x0 <= e.pos[0] <= x0 + dx + 1 and y0 <= e.pos[1] <= y0 + dy + 1 and z0 <= e.pos[2] <= z0 + dz + 1):
                return False
        return True

    def select(self, sel: str, ctx_dim: str | None = None, ctx_pos: tuple[float, float, float] | None = None) -> list[Any]:
        sel = sel.strip()
        if sel == self.player.name:
            return [self.player]
        m = re.match(r"^@([aeps])(?:\[(.*)\])?$", sel)
        if not m:
            return []
        filters: dict[str, str] = {}
        for part in _split_top(m.group(2) or ""):
            if "=" in part:
                k, v = part.split("=", 1)
                filters[k.strip()] = v.strip()
        if m.group(1) in "ap":
            p = self.player
            if "name" in filters and filters["name"] != p.name:
                return []
            if "advancements" in filters:
                adv = re.findall(r"([a-z0-9_:/]+)=true", filters["advancements"])
                if not all(a in p.advancements for a in adv):
                    return []
            return [p]
        out = [e for e in self.entities if self._entity_matches(e, filters, ctx_dim, ctx_pos)]
        if filters.get("sort") == "nearest" and ctx_pos is not None:
            out.sort(key=lambda e: math.dist(ctx_pos, e.pos))
        if "limit" in filters:
            out = out[: int(filters["limit"])]
        return out

    @staticmethod
    def holder(e: Any) -> str:
        """Score holder name of an entity (a UUID in the game; the entity id here)."""
        return e.name if isinstance(e, FakePlayer) else f"@{e.id}"

    def _holders(self, target: str, dim: str | None, pos: tuple[float, float, float] | None) -> list[str]:
        if target.startswith("@"):
            return [self.holder(e) for e in self.select(target, dim, pos)]
        return [target]

    # -- commands ----------------------------------------------------------------------------------------------
    def execute(self, command: str) -> str:
        self.log.append(command)
        for pat, fn in self._command_hooks:
            m = pat.search(command)
            if m:
                r = fn(self, m)
                if r is not None:
                    return r
        return self._run(command.strip(), None, None)

    def _run(self, cmd: str, dim: str | None, pos: tuple[float, float, float] | None) -> str:
        p = self.player
        if cmd.startswith("execute "):
            rest = cmd[len("execute ") :]
            executors: list[Any] | None = None
            while True:
                m = re.match(r"in (\S+) (.*)$", rest)
                if m:
                    dim, rest = m.group(1), m.group(2)
                    continue
                m = re.match(r"positioned (\S+) (\S+) (\S+) (.*)$", rest)
                if m:
                    pos = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
                    rest = m.group(4)
                    continue
                m = re.match(r"as (\S+) (.*)$", rest)
                if m:
                    executors = self.select(m.group(1), dim, pos)
                    rest = m.group(2)
                    continue
                break
            if rest.startswith("run "):
                if executors is not None:  # once per executing entity
                    out = ""
                    for _ in executors:
                        out = self._run(rest[4:], dim, pos)
                    return out if executors else "No entity was found"
                return self._run(rest[4:], dim, pos)
            m = re.match(r"if entity (.+)$", rest)
            if m:
                n = len(self.select(m.group(1), dim, pos))
                return f"Test passed, count: {n}" if n else "Test failed"
            m = re.match(r"if block (\S+) (\S+) (\S+) (\S+)$", rest)
            if m:
                key = (dim or "minecraft:overworld", int(m.group(1)), int(m.group(2)), int(m.group(3)))
                return "Test passed" if self.block_matches(key, m.group(4)) else "Test failed"
            return f"Unknown or incomplete command, see below for error {cmd}<--[HERE]"
        words = cmd.split()
        head = words[0]
        if head == "difficulty":
            if len(words) == 1:
                return f"The difficulty is {self.difficulty.capitalize()}"
            if words[1] == self.difficulty:
                return f"The difficulty did not change; it is already set to {words[1].capitalize()}"
            self.difficulty = words[1]
            return f"The difficulty has been set to {words[1].capitalize()}"
        if head == "gamerule":
            if len(words) == 2:
                return f"Gamerule {words[1]} is currently set to: {self.rules.get(words[1], 'true')}"
            self.rules[words[1]] = words[2]
            return f"Gamerule {words[1]} is now set to: {words[2]}"
        if head == "time":
            if words[1] == "set":
                self.daytime = int(words[2])
                return f"Set the time to {words[2]}"
            if words[1] == "query":
                v = {"daytime": self.daytime % 24000, "gametime": self.gametime, "day": self.daytime // 24000}[words[2]]
                return f"The time is {v}"
        if head == "weather":
            return "Changed the weather to clear"
        if head == "seed":
            return f"Seed: [{self.seed}]"
        if head == "gamemode":
            p.mode = words[1]
            return f"Set {p.name}'s game mode to {words[1].capitalize()} Mode"
        if head == "forceload":
            return "Marked chunk [0, 0] in minecraft:overworld to be force loaded"
        if head == "effect":
            if words[1] == "clear":
                p.effects.clear()
                return f"Removed every effect from {p.name}"
            eff = words[3]
            if eff == "minecraft:instant_health":
                p.health = p.max_health
            elif eff == "minecraft:saturation":
                p.food = 20
            else:
                p.effects.add(eff)
            return f"Applied effect {eff} to {p.name}"
        if head == "attribute":
            if words[3] == "base":
                p.max_health = float(words[5])
                p.health = min(p.health, p.max_health)
                return f"Set base value of attribute {words[2]} for entity {p.name} to {words[5]}"
            return f"Value of attribute {words[2]} for entity {p.name} is {_fmt(p.max_health)}"
        if head == "clear":
            if len(words) == 2:
                n = sum(p.inventory.values())
                p.inventory.clear()
                return f"Removed {n} items from player {p.name}" if n else f"No items were found on player {p.name}"
            item = self._ns(words[2])
            n = p.inventory[item]
            if len(words) > 3 and words[3] == "0":
                return f"Found {n} matching items on player {p.name}" if n else f"No items were found on player {p.name}"
            p.inventory[item] = 0
            return f"Removed {n} items from player {p.name}"
        if head == "give":
            item = re.split(r"[\[{]", self._ns(words[2]), maxsplit=1)[0]
            p.inventory[item] += int(words[-1])
            return f"Gave {words[-1]} [{item}] to {p.name}"
        if head == "replaceitem":
            item = self._ns(words[4])
            p.inventory[item] = int(words[5]) if len(words) > 5 else 1
            return f"Replaced a slot on {p.name} with [{item}]"
        if head == "tp":
            if self.select(words[1], dim, pos) != [p]:
                return "No entity was found"
            p.pos = [float(words[2]), float(words[3]), float(words[4])]
            if len(words) >= 7:
                p.yaw, p.pitch = float(words[5]), float(words[6])
            if dim:
                p.dim = dim
            return f"Teleported {p.name} to {words[2]}, {words[3]}, {words[4]}"
        if head == "spreadplayers":
            p.pos = [float(words[1]), 64.0, float(words[2])]
            if dim:
                p.dim = dim
            return "Spread 1 player around 0, 0 with an average distance of 0 blocks apart"
        if head == "spawnpoint":
            p.spawn = (int(float(words[2])), int(float(words[3])), int(float(words[4])))
            return f"Set spawn point to {words[2]}, {words[3]}, {words[4]} for {p.name}"
        if head == "kill":
            target = " ".join(words[1:])
            if target == p.name:
                self.kill_player()
                return f"Killed {p.name}"
            hit = self.select(target, dim, pos)
            for e in hit:
                if isinstance(e, FakeEntity):
                    self.entities.remove(e)
                    if p.vehicle == e.id:
                        p.vehicle = None
            return f"Killed {len(hit)} entities" if hit else "No entity was found"
        if head == "tag":
            for e in self.select(words[1], dim, pos):
                if isinstance(e, FakeEntity):
                    e.tags.add(words[3])
            return "Added tag"
        if head == "summon":
            etype = self._ns(words[1])
            x, y, z = (float(v) for v in words[2:5])
            nbt = parse_snbt(cmd.split(None, 5)[5]) if len(words) > 5 else {}
            e = self.add_entity(etype, [x, y, z], dim or "minecraft:overworld", nbt)
            for fn in self._summon_hooks.get(etype, []):
                fn(self, e)
            return f"Summoned new {etype.split(':')[1].replace('_', ' ').title()}"
        if head == "setblock":
            x, y, z = int(words[1]), int(words[2]), int(words[3])
            block = cmd.split(None, 4)[4].rsplit(" ", 1)[0] if cmd.split()[-1] in ("replace", "destroy", "keep") else cmd.split(None, 4)[4]
            if words[-1] == "destroy":
                pass
            self.set_block(x, y, z, block, dim or "minecraft:overworld")
            return f"Changed the block at {x}, {y}, {z}"
        if head == "clone":
            x1, y1, z1, x2, y2, z2, dx, dy, dz = (int(v) for v in words[1:10])
            predicate = words[11] if len(words) > 11 and words[10] == "filtered" else None
            d = dim or "minecraft:overworld"
            n = 0
            for xx in range(min(x1, x2), max(x1, x2) + 1):
                for yy in range(min(y1, y2), max(y1, y2) + 1):
                    for zz in range(min(z1, z2), max(z1, z2) + 1):
                        key = (d, xx, yy, zz)
                        if predicate is not None and not self.block_matches(key, predicate):
                            continue
                        b = self.blocks.get(key, "minecraft:air")
                        states = self.block_states.get(key, {})
                        st = "[" + ",".join(f"{k}={v}" for k, v in states.items()) + "]" if states else ""
                        self.set_block(dx + xx - min(x1, x2), dy + yy - min(y1, y2), dz + zz - min(z1, z2), b + st, d)
                        n += 1
            return f"Successfully cloned {n} blocks" if n else "No blocks were cloned"
        if head == "fill":
            x1, y1, z1, x2, y2, z2 = (int(v) for v in words[1:7])
            block = words[7]
            n = 0
            for xx in range(min(x1, x2), max(x1, x2) + 1):
                for yy in range(min(y1, y2), max(y1, y2) + 1):
                    for zz in range(min(z1, z2), max(z1, z2) + 1):
                        self.set_block(xx, yy, zz, block, dim or "minecraft:overworld")
                        n += 1
            return f"Successfully filled {n} blocks"
        if head == "scoreboard":
            if words[1] == "objectives" and words[2] == "add":
                if words[3] in self.objectives:
                    return "An objective already exists by that name"
                self.objectives[words[3]] = words[4]
                return f"Created new objective [{words[3]}]"
            if words[1] == "players" and words[2] in ("set", "add"):
                holders = self._holders(words[3], dim, pos)
                for h in holders:
                    base = 0 if words[2] == "set" else self.scores.get((words[4], h), 0)
                    self.scores[(words[4], h)] = base + int(words[5])
                if not holders:
                    return "No entity was found"
                return f"Set [{words[4]}] for {words[3]} to {words[5]}"
            if words[1] == "players" and words[2] == "get":
                v = self.scores.get((words[4], words[3]))
                return f"Can't get value of {words[4]} for {words[3]}; none is set" if v is None else f"{words[3]} has {v} [{words[4]}]"
        if head == "locate":
            fn = self.structures.get(words[1])
            here = pos or (0.0, 64.0, 0.0)
            res = fn(here, dim or "minecraft:overworld") if fn else None
            if res is None:
                return "Could not find that structure nearby"
            d = int(math.hypot(res[0] - here[0], res[1] - here[2]))
            return f"The nearest {words[1]} is at [{res[0]}, ~, {res[1]}] ({d} blocks away)"
        if head == "data":
            return self._data(cmd, dim, pos)
        return f"Unknown or incomplete command, see below for error {cmd}<--[HERE]"

    def _data(self, cmd: str, dim: str | None, pos: tuple[float, float, float] | None) -> str:
        p = self.player
        m = re.match(r"data get block (\S+) (\S+) (\S+) (\S+)$", cmd)
        if m:
            key = (dim or "minecraft:overworld", int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if key not in self.blocks:
                return "The target block is not a block entity"
            items = self.block_nbt.get(key, {}).get("Items")
            if not items:
                return "Found no elements matching Items"
            body = ", ".join(f'{{Slot: {i.get("Slot", 0)}b, id: "{i["id"]}", Count: {i["Count"]}b}}' for i in items)
            return f"{key[1]}, {key[2]}, {key[3]} has the following block data: [{body}]"
        m = re.match(r"data merge entity (\S+) (.+)$", cmd)
        if m:
            hit = [e for e in self.select(m.group(1), dim, pos) if isinstance(e, FakeEntity)]
            if not hit:
                return "No entity was found"
            for e in hit:
                e.nbt.update(parse_snbt(m.group(2)))
                for fn in self._summon_hooks.get("merge:" + e.type, []):
                    fn(self, e)
            return f"Modified entity data of {hit[0].type}"
        m = re.match(r"data get entity (\S+)(?: (\S+))?(?: (\S+))?$", cmd)
        if not m:
            return f"Unknown or incomplete command {cmd}<--[HERE]"
        target, path = m.group(1), m.group(2)
        found = self.select(target, dim, pos)
        if not found:
            return "No entity was found"
        t = found[0]
        if isinstance(t, FakePlayer):
            vals: dict[str, str] = {
                "Health": f"{t.health}f",
                "foodLevel": str(t.food),
                "AbsorptionAmount": "0.0f",
                "Pos": f"[{t.pos[0]}d, {t.pos[1]}d, {t.pos[2]}d]",
                "Dimension": f'"{t.dim}"',
            }
            if t.spawn is not None:
                vals.update({"SpawnX": str(t.spawn[0]), "SpawnY": str(t.spawn[1]), "SpawnZ": str(t.spawn[2]), "SpawnDimension": '"minecraft:overworld"'})
            vals["SleepTimer"] = "1s" if t.sleeping else "0s"
            vals["Fire"] = f"{t.fire}s"
            ride = next((e for e in self.entities if e.id == t.vehicle), None) if t.vehicle is not None else None
            if ride is not None:
                vals["RootVehicle.Entity.id"] = f'"{ride.type}"'
            name = t.name
        else:
            vals = {"Pos": f"[{t.pos[0]}d, {t.pos[1]}d, {t.pos[2]}d]"}
            for k, v in t.nbt.items():
                if isinstance(v, bool):
                    vals[k] = "1b" if v else "0b"
                elif isinstance(v, (int, float)):
                    vals[k] = f"{v}f" if isinstance(v, float) else str(v)
            name = t.type.split(":")[1].replace("_", " ").title()
        if path is None:
            return f"{name} has the following entity data: {{...}}"
        if path not in vals:
            return f"Found no elements matching {path}"
        return f"{name} has the following entity data: {vals[path]}"


# --- RCON over memory --------------------------------------------------------------------------------------------


class MemoryRcon:
    """An RconTransport that talks the RCON wire format to a FakeServer (fragmenting like Minecraft)."""

    def __init__(self, server: FakeServer, *, fragment: int = 4096, coalesce: bool = False) -> None:
        """``coalesce=True`` models the 1.16.1 server's socket reads: everything the client wrote
        since the server's last read arrives in one read, and a read that does not hold exactly one
        packet closes the connection (as ``RconClient`` thread does when the declared length differs
        from the bytes read)."""
        self.server = server
        self.fragment = fragment
        self.coalesce = coalesce
        self._out = bytearray()
        self._inbuf = bytearray()
        self._pending = bytearray()
        self._authed = False
        self.closed = False
        self.packets_received = 0
        self.dropped_for_coalescing = 0

    @classmethod
    def opener(cls, server: FakeServer, **kw: Any) -> Callable[[str, int], Awaitable["MemoryRcon"]]:
        async def _open(host: str, port: int) -> "MemoryRcon":
            return cls(server, **kw)

        return _open

    async def write(self, data: bytes) -> None:
        if self.closed:
            raise ConnectionResetError("the server closed the RCON connection")
        if self.coalesce:
            self._pending.extend(data)
            return
        self._feed(data)

    def _server_read(self) -> None:
        """One socket read on the server side (coalescing mode)."""
        data, self._pending = bytes(self._pending), bytearray()
        if len(data) < 4 or struct.unpack("<i", data[:4])[0] != len(data) - 4:
            self.closed = True
            self.dropped_for_coalescing += 1
            return
        self._feed(data)

    def _feed(self, data: bytes) -> None:
        self._inbuf.extend(data)
        while len(self._inbuf) >= 4:
            (n,) = struct.unpack("<i", self._inbuf[:4])
            if len(self._inbuf) < 4 + n:
                break
            rid, ptype, body = decode_packet(bytes(self._inbuf[4 : 4 + n]))
            del self._inbuf[: 4 + n]
            self.packets_received += 1
            self._handle(rid, ptype, body)

    def _handle(self, rid: int, ptype: int, body: str) -> None:
        if ptype == TYPE_LOGIN:
            self._authed = body == self.server.password
            self._out.extend(encode_packet(rid if self._authed else -1, TYPE_AUTH_RESPONSE, ""))
            return
        if not self._authed:
            self._out.extend(encode_packet(-1, TYPE_AUTH_RESPONSE, ""))
            return
        if ptype == TYPE_COMMAND:
            text = self.server.execute(body)
            chunks = [text[i : i + self.fragment] for i in range(0, len(text), self.fragment)] or [""]
            for c in chunks:
                self._out.extend(encode_packet(rid, TYPE_RESPONSE, c))
            return
        self._out.extend(encode_packet(rid, TYPE_RESPONSE, f"Unknown request {ptype:x}"))

    async def read_exactly(self, n: int) -> bytes:
        if self.coalesce and self._pending and not self.closed:
            self._server_read()
        if self.closed and len(self._out) < n:
            raise ConnectionResetError("the server closed the RCON connection")
        if len(self._out) < n:
            raise asyncio.IncompleteReadError(bytes(self._out), n)
        data = bytes(self._out[:n])
        del self._out[:n]
        return data

    async def close(self) -> None:
        self.closed = True


# --- subject body ---------------------------------------------------------------------------------------------------


@dataclass
class FakeActuator(RecordingActuator):
    """Records calls and forwards look/use/attack to the fake server's hooks."""

    server: FakeServer | None = None

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        if self.server is not None:
            self.server.player.yaw, self.server.player.pitch = yaw_deg, pitch_deg
        return self._rec("look", yaw_deg, pitch_deg, mode)

    async def use(self, hold_ticks: int) -> PrimitiveResult:
        res = self._rec("use", hold_ticks)
        if self.server is not None and self.server.on_use is not None:
            self.server.on_use(self.server)
        return res

    async def attack(self, hold_ticks: int) -> PrimitiveResult:
        res = self._rec("attack", hold_ticks)
        if self.server is not None and self.server.on_attack is not None:
            self.server.on_attack(self.server)
        return res


def fake_subject_body(server: FakeServer) -> tuple[ComposedBody, FakeActuator, GameClock]:
    clock = GameClock()
    act = FakeActuator(server=server)
    body, _ = make_composed_body(clock=clock, actuator=act)
    return body, act, clock


class FakeServerController:
    """World rotation for the fake server: ``rotate(seed)`` resets the world and calls ``on_new_world``."""

    def __init__(self, server: FakeServer, on_new_world: Callable[[FakeServer, int], None] | None = None, *, rng_seed: int = 7) -> None:
        self.server = server
        self.on_new_world = on_new_world
        self.rotations = 0
        self._rng = random.Random(rng_seed)
        self.level_name: str | None = None

    async def rotate(self, seed: int | None) -> int:
        s = seed if seed is not None else self._rng.randrange(1, 2**31)
        self.server.new_world(s)
        self.rotations += 1
        self.level_name = f"rsgv_{s}"
        if self.on_new_world is not None:
            self.on_new_world(self.server, s)
        return s


class ScriptedSubject:
    """A SubjectAgent whose attempts run ``fn(ctx)`` (synchronous or async)."""

    def __init__(self, fn: Callable[[AttemptContext], Any], *, name: str = "scripted") -> None:
        self.fn = fn
        self.name = name
        self.attempts: list[AttemptContext] = []

    async def attempt(self, ctx: AttemptContext) -> AttemptReport:
        self.attempts.append(ctx)
        out = self.fn(ctx)
        if asyncio.iscoroutine(out):
            out = await out
        return out if isinstance(out, AttemptReport) else AttemptReport(status="succeeded")


def fake_world_info(server: FakeServer) -> WorldInfo:
    return WorldInfo(seed=server.seed, difficulty=server.difficulty, level_name="fake")


__all__ = [
    "FakeActuator",
    "FakeEntity",
    "FakePlayer",
    "FakeServer",
    "FakeServerController",
    "MemoryRcon",
    "ScriptedSubject",
    "fake_subject_body",
    "fake_world_info",
    "parse_snbt",
    "validator_tokens",
]


FakeServer.__test__ = False  # type: ignore[attr-defined]


async def connected_fake_driver(
    server: FakeServer,
    *tokens: CapabilityToken,
    body: bool = True,
    controller: FakeServerController | None = None,
    data: Any | None = None,
    frames: Any | None = None,
    game_version: str | None = GAME_VERSION,
    coalesce: bool = True,
) -> tuple[Any, FakeActuator | None]:
    """A started RconBridgeDriver talking real RCON bytes to ``server`` (fake time, optional body).

    The fake world is declared to run ``game_version`` (``None``: unverified). The transport
    coalesces client writes like the real server's socket reads, so a client that ever has two
    requests in flight fails here too.
    """
    from .rcon import RconClient
    from .rcon_driver import RconBridgeDriver

    rcon = RconClient(*tokens, host="127.0.0.1", port=0, password=server.password, opener=MemoryRcon.opener(server, coalesce=coalesce))
    b = act = None
    clock = None
    if body:
        b, act, clock = fake_subject_body(server)
    drv = RconBridgeDriver(
        rcon, player=server.player.name, body=b, clock=clock, server=controller, data=data, frames=frames,
        game_version=game_version, version_source="FakeServer (declared by the test)",
        sleep=server.sleep, monotonic=server.monotonic,
    )
    await drv.start()
    return drv, act


__all__.append("connected_fake_driver")
