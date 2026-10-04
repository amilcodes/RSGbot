"""Minecraft 1.16.1 server commands (builders) and their feedback text (parsers).

The validation world talks to a dedicated 1.16.1 server through RCON, which returns the
English feedback of each command as plain text. Builders here produce exact 1.16.1 syntax
(``replaceitem`` rather than the 1.17 ``item`` command, ``locate`` with lower-case structure
ids, ``attribute ... base set``); parsers turn the feedback back into numbers and raise
:class:`~rsg.validation.errors.ReplyParseError` on anything unexpected, so a misread reply can
never become a measurement.

Every entity the harness summons carries the tag :data:`HARNESS_TAG` so ``cleanup`` can remove
exactly what the harness created.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from rsg.core.units import Dimension

from .errors import CommandFailed, ReplyParseError

HARNESS_TAG = "rsgv"
"""Scoreboard tag placed on every entity the validation harness summons."""

DAMAGE_OBJECTIVE = "rsgv_dmg"
"""Scoreboard objective tracking ``minecraft.custom:minecraft.damage_taken`` (tenths of HP)."""

DEATH_OBJECTIVE = "rsgv_deaths"
"""Scoreboard objective tracking ``deathCount``."""

ERROR_MARKERS: tuple[str, ...] = (
    "Unknown or incomplete command",
    "Incorrect argument",
    "No entity was found",
    "No player was found",
    "Could not",
    "Unable to",
    "Found no elements matching",
    "Expected ",
    "Invalid ",
    "That position is not loaded",
    "Can't ",
    "Unknown ",
    "<--[HERE]",
)
"""Substrings of 1.16.1 feedback that mean the command failed (en_us)."""


@dataclass(frozen=True)
class CommandReply:
    """One command and the server's feedback text."""

    command: str
    text: str

    @property
    def ok(self) -> bool:
        return not is_error_reply(self.text)

    def raise_for_error(self) -> "CommandReply":
        if not self.ok:
            raise CommandFailed(self.command, self.text)
        return self


def is_error_reply(text: str) -> bool:
    return any(m in text for m in ERROR_MARKERS)


# --- formatting --------------------------------------------------------------------------------------------------


def fmt(x: float | int) -> str:
    """Compact decimal for a coordinate or number (``3`` not ``3.0``; never exponent notation)."""
    if isinstance(x, bool):
        raise TypeError("booleans are not coordinates")
    xf = float(x)
    if not math.isfinite(xf):
        raise ValueError(f"non-finite number {x!r}")
    if xf.is_integer():
        return str(int(xf))
    return f"{xf:.4f}".rstrip("0").rstrip(".")


def xyz(x: float, y: float, z: float) -> str:
    return f"{fmt(x)} {fmt(y)} {fmt(z)}"


def _ns(name: str) -> str:
    """Namespace a block / item / entity id; block states and NBT after the id are kept."""
    head = re.split(r"[\[{]", name, maxsplit=1)[0]
    return name if ":" in head else f"minecraft:{name}"


def in_dimension(dimension: Dimension | str | None, command: str) -> str:
    """Wrap ``command`` in ``execute in <dimension> run`` when a dimension is given."""
    if dimension is None:
        return command
    return f"execute in {Dimension(dimension).value} run {command}"


def snbt(value: Any) -> str:
    """Render a small Python value as SNBT (dicts, lists, str, bool as byte, int, float as double)."""
    if isinstance(value, bool):
        return "1b" if value else "0b"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{fmt(value)}d"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, Mapping):
        return "{" + ",".join(f"{k}:{snbt(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(snbt(v) for v in value) + "]"
    raise TypeError(f"cannot render {type(value).__name__} as SNBT")


def selector(base: str = "@e", **filters: Any) -> str:
    """Entity selector, e.g. ``selector(type='blaze', tag=HARNESS_TAG, limit=1)``."""
    parts: list[str] = []
    for k, v in filters.items():
        if v is None:
            continue
        if k == "type":
            v = _ns(str(v))
        elif k == "nbt":
            v = snbt(v)
        elif isinstance(v, bool):
            v = "true" if v else "false"
        parts.append(f"{k}={v}")
    return f"{base}[{','.join(parts)}]" if parts else base


# --- builders ----------------------------------------------------------------------------------------------------


def teleport(target: str, x: float, y: float, z: float, yaw: float | None = None, pitch: float | None = None, *, dimension: Dimension | str | None = None) -> str:
    rot = "" if yaw is None else f" {fmt(yaw)} {fmt(pitch if pitch is not None else 0.0)}"
    return in_dimension(dimension, f"tp {target} {xyz(x, y, z)}{rot}")


def summon(entity: str, x: float, y: float, z: float, nbt: Mapping[str, Any] | None = None, *, dimension: Dimension | str | None = None, tag: bool = True) -> str:
    data = dict(nbt or {})
    if tag:
        tags = list(data.get("Tags", []))
        if HARNESS_TAG not in tags:
            tags.append(HARNESS_TAG)
        data["Tags"] = tags
    payload = f" {snbt(data)}" if data else ""
    return in_dimension(dimension, f"summon {_ns(entity)} {xyz(x, y, z)}{payload}")


def setblock(x: int, y: int, z: int, block: str, *, mode: str = "replace", dimension: Dimension | str | None = None) -> str:
    if mode not in ("replace", "destroy", "keep"):
        raise ValueError(f"bad setblock mode {mode!r}")
    return in_dimension(dimension, f"setblock {xyz(x, y, z)} {_ns(block)} {mode}")


def fill(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, block: str, *, mode: str = "replace", dimension: Dimension | str | None = None) -> str:
    if mode not in ("replace", "destroy", "keep", "hollow", "outline"):
        raise ValueError(f"bad fill mode {mode!r}")
    return in_dimension(dimension, f"fill {xyz(x1, y1, z1)} {xyz(x2, y2, z2)} {_ns(block)} {mode}")


def effect_give(target: str, effect: str, seconds: int, amplifier: int = 0, *, hide_particles: bool = True) -> str:
    return f"effect give {target} {_ns(effect)} {int(seconds)} {int(amplifier)} {'true' if hide_particles else 'false'}"


def effect_clear(target: str) -> str:
    return f"effect clear {target}"


def gamerule(name: str, value: bool | int | None = None) -> str:
    if value is None:
        return f"gamerule {name}"
    v = ("true" if value else "false") if isinstance(value, bool) else str(int(value))
    return f"gamerule {name} {v}"


def difficulty(name: str | None = None) -> str:
    if name is None:
        return "difficulty"
    if name not in ("peaceful", "easy", "normal", "hard"):
        raise ValueError(f"bad difficulty {name!r}")
    return f"difficulty {name}"


def time_set(ticks: int) -> str:
    return f"time set {int(ticks)}"


def time_query(which: str = "daytime") -> str:
    if which not in ("daytime", "gametime", "day"):
        raise ValueError(f"bad time query {which!r}")
    return f"time query {which}"


def weather_clear(seconds: int = 1_000_000) -> str:
    return f"weather clear {int(seconds)}"


def gamemode(mode: str, target: str) -> str:
    if mode not in ("survival", "creative", "adventure", "spectator"):
        raise ValueError(f"bad game mode {mode!r}")
    return f"gamemode {mode} {target}"


def give(target: str, item: str, count: int = 1, nbt: Mapping[str, Any] | None = None) -> str:
    tag = snbt(dict(nbt)) if nbt else ""
    return f"give {target} {_ns(item)}{tag} {int(count)}"


def spreadplayers(x: float, z: float, target: str, *, spread: float = 0, max_range: float = 1, dimension: Dimension | str | None = None) -> str:
    """Put ``target`` on the surface near (x, z) (1.16.1 ``spreadplayers``; it picks the top block)."""
    return in_dimension(dimension, f"spreadplayers {fmt(x)} {fmt(z)} {fmt(spread)} {fmt(max_range)} false {target}")


def clear(target: str, item: str | None = None, max_count: int | None = None) -> str:
    """``clear``; ``max_count=0`` only counts (1.16.1 reports "Found N matching items")."""
    cmd = f"clear {target}"
    if item is not None:
        cmd += f" {_ns(item)}"
        if max_count is not None:
            cmd += f" {int(max_count)}"
    elif max_count is not None:
        raise ValueError("max_count needs an item")
    return cmd


def replaceitem(target: str, slot: str, item: str, count: int = 1) -> str:
    """1.16.1 ``replaceitem entity`` (renamed ``item replace`` in 1.17)."""
    return f"replaceitem entity {target} {slot} {_ns(item)} {int(count)}"


def attribute_base_set(target: str, attribute: str, value: float) -> str:
    return f"attribute {target} {_ns(attribute)} base set {fmt(value)}"


def attribute_get(target: str, attribute: str) -> str:
    return f"attribute {target} {_ns(attribute)} get"


def data_get_entity(target: str, path: str | None = None, scale: float | None = None) -> str:
    cmd = f"data get entity {target}"
    if path is not None:
        cmd += f" {path}"
        if scale is not None:
            cmd += f" {fmt(scale)}"
    return cmd


def data_merge_entity(target: str, nbt: Mapping[str, Any]) -> str:
    return f"data merge entity {target} {snbt(dict(nbt))}"


def execute_if_entity(sel: str) -> str:
    return f"execute if entity {sel}"


def execute_if_block(x: int, y: int, z: int, block: str, *, dimension: Dimension | str | None = None) -> str:
    inner = f"if block {xyz(x, y, z)} {_ns(block)}"
    if dimension is None:
        return f"execute {inner}"
    return f"execute in {Dimension(dimension).value} {inner}"


def kill(sel: str) -> str:
    return f"kill {sel}"


def scoreboard_add(objective: str, criterion: str) -> str:
    return f"scoreboard objectives add {objective} {criterion}"


def scoreboard_get(target: str, objective: str) -> str:
    return f"scoreboard players get {target} {objective}"


def scoreboard_set(target: str, objective: str, value: int) -> str:
    return f"scoreboard players set {target} {objective} {int(value)}"


def locate(structure: str, *, at: tuple[float, float, float] | None = None, dimension: Dimension | str | None = None) -> str:
    """``locate`` from a position (RCON's own source sits at the world spawn)."""
    s = structure.lower().removeprefix("minecraft:")
    parts = ["execute"]
    if dimension is not None:
        parts.append(f"in {Dimension(dimension).value}")
    if at is not None:
        parts.append(f"positioned {xyz(*at)}")
    if len(parts) == 1:
        return f"locate {s}"
    return " ".join(parts) + f" run locate {s}"


def forceload_add(x: int, z: int, *, dimension: Dimension | str | None = None) -> str:
    return in_dimension(dimension, f"forceload add {int(x)} {int(z)}")


def spawnpoint(target: str, x: int, y: int, z: int) -> str:
    return f"spawnpoint {target} {xyz(x, y, z)}"


def seed() -> str:
    return "seed"


def clone_filtered(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, dx: int, dy: int, dz: int, block: str, *, dimension: Dimension | str | None = None) -> str:
    """``clone`` copying only blocks matching ``block`` (a block predicate, states allowed) to ``(dx, dy, dz)``.

    The source is left untouched; the reply counts the matching blocks, which makes a
    region query without one command per block (:func:`parse_clone_count`).
    """
    return in_dimension(dimension, f"clone {xyz(x1, y1, z1)} {xyz(x2, y2, z2)} {xyz(dx, dy, dz)} filtered {_ns(block)}")


def entity_scores_add(target: str, objective: str, value: int = 1) -> str:
    return f"scoreboard players add {target} {objective} {int(value)}"


def execute_as(sel: str, command: str) -> str:
    return f"execute as {sel} run {command}"


def tag_add(sel: str, tag: str) -> str:
    return f"tag {sel} add {tag}"


# --- parsers -----------------------------------------------------------------------------------------------------

_NUM = r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?"
_ENTITY_DATA = re.compile(r"has the following entity data: (?P<data>.+?)\s*$", re.S)
_SCALED = re.compile(rf" is (?P<v>{_NUM})\s*$")
_TIME = re.compile(rf"^The time is (?P<v>{_NUM})\s*$")
_PASS_COUNT = re.compile(r"^Test passed, count: (?P<n>\d+)\s*$")
_FAIL_COUNT = re.compile(r"^Test failed, count: (?P<n>\d+)\s*$")
_LOCATE = re.compile(r"The nearest (?P<what>\S+) is at \[(?P<x>-?\d+), (?P<y>~|-?\d+), (?P<z>-?\d+)\] \((?P<d>\d+) blocks away\)")
_CLEAR_FOUND = re.compile(r"^Found (?P<n>\d+) matching items? on (?:player )?(?P<who>.+?)\s*$")
_CLEAR_NONE = re.compile(r"^No items were found on (?:player )?(?P<who>.+?)\s*$")
_SCORE = re.compile(rf"^(?P<who>\S+) has (?P<v>-?\d+) \[(?P<obj>[^\]]+)\]\s*$")
_SCORE_NULL = re.compile(r"^Can't get value of (?P<obj>\S+) for (?P<who>\S+); none is set\s*$")
_SEED = re.compile(r"^Seed: \[(?P<v>-?\d+)\]\s*$")
_DIFFICULTY = re.compile(r"^The difficulty is (?P<v>\w+)\s*$")
_ATTRIBUTE = re.compile(rf"^Value of attribute .+ is (?P<v>{_NUM})\s*$")
_SNBT_NUM = re.compile(rf"^(?P<v>{_NUM})[bBsSlLfFdD]?$")


def parse_snbt_number(text: str) -> float:
    m = _SNBT_NUM.match(text.strip())
    if not m:
        raise ReplyParseError("SNBT number", text)
    return float(m.group("v"))


def parse_snbt_number_list(text: str) -> list[float]:
    t = text.strip()
    if not (t.startswith("[") and t.endswith("]")):
        raise ReplyParseError("SNBT list", text)
    body = t[1:-1].strip()
    if body.startswith(("I;", "L;", "B;")):
        body = body[2:]
    if not body:
        return []
    return [parse_snbt_number(p) for p in body.split(",")]


def parse_snbt_string(text: str) -> str:
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        return t[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    raise ReplyParseError("SNBT string", text)


def entity_data(reply: str) -> str:
    """The SNBT payload of ``data get entity`` feedback."""
    m = _ENTITY_DATA.search(reply)
    if not m:
        raise ReplyParseError("entity data", reply)
    return m.group("data")


def parse_entity_number(reply: str) -> float:
    """``data get entity <t> <path> [scale]`` feedback as a float (both 1.16.1 phrasings)."""
    m = _SCALED.search(reply)
    if m and "after scale factor" in reply:
        return float(m.group("v"))
    return parse_snbt_number(entity_data(reply))


def parse_attribute_value(reply: str) -> float:
    """``attribute <t> <a> get`` feedback ("Value of attribute ... is 20.0")."""
    m = _ATTRIBUTE.match(reply.strip())
    if not m:
        raise ReplyParseError("attribute value", reply)
    return float(m.group("v"))


def parse_entity_vec3(reply: str) -> tuple[float, float, float]:
    vals = parse_snbt_number_list(entity_data(reply))
    if len(vals) != 3:
        raise ReplyParseError("3-vector", reply)
    return vals[0], vals[1], vals[2]


def parse_entity_string(reply: str) -> str:
    return parse_snbt_string(entity_data(reply))


def parse_time(reply: str) -> int:
    m = _TIME.match(reply.strip())
    if not m:
        raise ReplyParseError("time", reply)
    return int(float(m.group("v")))


def parse_execute_count(reply: str) -> int:
    """``execute if entity`` feedback: the matching count (0 for "Test failed")."""
    t = reply.strip()
    m = _PASS_COUNT.match(t)
    if m:
        return int(m.group("n"))
    m = _FAIL_COUNT.match(t)
    if m:
        return 0
    if t == "Test passed":
        return 1
    if t == "Test failed":
        return 0
    raise ReplyParseError("execute count", reply)


def parse_execute_test(reply: str) -> bool:
    return parse_execute_count(reply) > 0


_CLONE_OK = re.compile(r"^Successfully cloned (?P<n>\d+) blocks?\s*$")


def parse_clone_count(reply: str) -> int:
    """``clone`` feedback: blocks cloned (0 for "No blocks were cloned")."""
    t = reply.strip()
    m = _CLONE_OK.match(t)
    if m:
        return int(m.group("n"))
    if t.startswith("No blocks were cloned"):
        return 0
    raise ReplyParseError("clone count", reply)


@dataclass(frozen=True)
class LocateResult:
    structure: str
    x: int
    y: int | None
    z: int
    distance: int


def parse_locate(reply: str) -> LocateResult | None:
    """``locate`` feedback; ``None`` when the structure was not found nearby."""
    m = _LOCATE.search(reply)
    if m:
        y = None if m.group("y") == "~" else int(m.group("y"))
        return LocateResult(m.group("what"), int(m.group("x")), y, int(m.group("z")), int(m.group("d")))
    if "Could not find" in reply or "Unable to find" in reply:
        return None
    raise ReplyParseError("locate", reply)


def parse_clear_count(reply: str) -> int:
    t = reply.strip()
    m = _CLEAR_FOUND.match(t)
    if m:
        return int(m.group("n"))
    if _CLEAR_NONE.match(t):
        return 0
    raise ReplyParseError("clear count", reply)


def parse_score(reply: str) -> int | None:
    """``scoreboard players get`` feedback; ``None`` when no score is set."""
    t = reply.strip()
    m = _SCORE.match(t)
    if m:
        return int(m.group("v"))
    if _SCORE_NULL.match(t):
        return None
    raise ReplyParseError("score", reply)


def parse_seed(reply: str) -> int:
    m = _SEED.match(reply.strip())
    if not m:
        raise ReplyParseError("seed", reply)
    return int(m.group("v"))


def parse_difficulty(reply: str) -> str:
    m = _DIFFICULTY.match(reply.strip())
    if not m:
        raise ReplyParseError("difficulty", reply)
    return m.group("v").lower()


def block_box(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> Iterable[tuple[int, int, int]]:
    """Every block position in the inclusive box."""
    for x in range(min(x1, x2), max(x1, x2) + 1):
        for y in range(min(y1, y2), max(y1, y2) + 1):
            for z in range(min(z1, z2), max(z1, z2) + 1):
                yield (x, y, z)


def horizontal_distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[-1]) - float(b[-1]))
