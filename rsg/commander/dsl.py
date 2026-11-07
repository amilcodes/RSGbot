"""The Commander's program DSL: models, the op table, the clause grammar, wire schemas, parsing.

A **program** is 1-5 typed steps. Each step names an ``op`` from :data:`OPS` with arguments,
an IGT budget, guards (extra abort conditions), expected postconditions and an ``on_fail``
policy. The model writes it through structured output; code validates everything here
(all-or-nothing, nothing coerced, NaN / Infinity rejected) and :mod:`rsg.commander.compile`
turns it into skill calls.

Two wire forms (docs/COMMANDER.md 5.2, [R5]):

* ``compact`` (default): the program skeleton is typed JSON (intent, confidence, escalate,
  steps with ``op`` as an enum, ``budget_s``, ``on_fail``), and args / guards / expects /
  landmarks are short clause strings in the grammar below.
* ``typed`` (the A/B arm): guards, expects and targets are typed objects; op args travel as
  one JSON string (``args_json``), the design's documented fallback for providers whose
  grammar refuses a per-op ``anyOf`` (deviation from 5.2, recorded in the module notes).

Clause grammar (strict; no free text, no defaults the op table does not list)::

    args    := (key "=" value) ( " " key "=" value )*
    value   := number | "true" | "false" | item | target | items | word
    item    := "#logs" | "#planks" | "#pickaxes" | ... | "minecraft:oak_log" | "oak_log"
    items   := item ":" int ("," item ":" int)*          (craft: items=wooden_pickaxe:1,stick:4)
    target  := "L3" | "spot:t0" | "mark:C" | "cell:e2" | "xyz:X/Y/Z" | "bearing:YAW[/DIST]" | "px:U/V[@IMG]"
    guard   := name [ "(" arg ("," arg)* ")" ] [ ":done" ]  e.g. no_progress(6s,1b), item_at_least(cobblestone,6):done
    expect  := name "(" arg ("," arg)* ")"                e.g. has_item(#logs,4), near(spot:t0,4), y_between(55,62)
    landmark:= "name=<word_or_underscored> kind=<word> target=<target>"
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.knowledge.objective_tree import TreeOp

# --- items --------------------------------------------------------------------------------------------------------

_WOODS = ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")
ITEM_GROUPS: dict[str, tuple[str, ...]] = {
    "#logs": tuple(f"minecraft:{w}_log" for w in _WOODS),
    "#planks": tuple(f"minecraft:{w}_planks" for w in (*_WOODS, "crimson", "warped")),
    "#pickaxes": tuple(f"minecraft:{m}_pickaxe" for m in ("wooden", "stone", "iron", "golden", "diamond", "netherite")),
    "#stone_or_better_pickaxes": tuple(f"minecraft:{m}_pickaxe" for m in ("stone", "iron", "diamond", "netherite")),
    "#axes": tuple(f"minecraft:{m}_axe" for m in ("wooden", "stone", "iron", "golden", "diamond", "netherite")),
    "#beds": tuple(f"minecraft:{c}_bed" for c in ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")),
    "#boats": tuple(f"minecraft:{w}_boat" for w in _WOODS),
    "#food": tuple(f"minecraft:{f}" for f in ("bread", "cooked_beef", "cooked_porkchop", "cooked_mutton", "cooked_chicken", "cooked_cod", "cooked_salmon", "baked_potato", "apple", "golden_carrot", "carrot", "potato", "beef", "porkchop", "mutton", "chicken", "cod", "salmon", "melon_slice", "sweet_berries", "rotten_flesh")),
}
_ITEM_RE = re.compile(r"^(minecraft:)?[a-z0-9_]{2,48}$")
DIMENSIONS = {"overworld": "minecraft:overworld", "the_nether": "minecraft:the_nether", "nether": "minecraft:the_nether", "the_end": "minecraft:the_end", "end": "minecraft:the_end"}


class DslError(ValueError):
    """One validator error (the message goes back to the model in the repair round)."""


def norm_item(s: str) -> str:
    """``oak_log`` -> ``minecraft:oak_log``; ``#logs`` stays a group. Raises DslError."""
    t = str(s).strip().lower()
    if t.startswith("#"):
        if t not in ITEM_GROUPS:
            raise DslError(f"unknown item group {s!r} (known: {', '.join(sorted(ITEM_GROUPS))})")
        return t
    if not _ITEM_RE.match(t):
        raise DslError(f"bad item id {s!r}")
    return t if t.startswith("minecraft:") else f"minecraft:{t}"


def item_members(item: str) -> tuple[str, ...]:
    return ITEM_GROUPS.get(item, (item,))


def norm_dimension(s: str) -> str:
    t = str(s).strip().lower().removeprefix("minecraft:")
    if t not in DIMENSIONS:
        raise DslError(f"unknown dimension {s!r} (overworld, the_nether, the_end)")
    return DIMENSIONS[t]


# --- targets ------------------------------------------------------------------------------------------------------

TargetKind = Literal["landmark", "xyz", "spot", "mark", "cell", "pixel", "bearing"]
_CELL_RE = re.compile(r"^[a-h][1-4]$")
_MARK_RE = re.compile(r"^[A-H]$")


class TargetRef(BaseModel):
    """Where a step points. Numbers only from F3 / the ledgers; pixels only via marks or cells ([R7])."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: TargetKind
    landmark: str | None = None  # L<n>
    xyz: tuple[float, float, float] | None = None
    spot: str | None = None  # t<n>
    mark: str | None = None  # A..H
    cell: str | None = None  # a1..h4
    pixel: tuple[float, float] | None = None
    image: int | None = None
    bearing_deg: float | None = None
    distance: float | None = None

    def clause(self) -> str:
        k = self.kind
        if k == "landmark":
            return str(self.landmark)
        if k == "spot":
            return f"spot:{self.spot}"
        if k == "mark":
            return f"mark:{self.mark}"
        if k == "cell":
            return f"cell:{self.cell}"
        if k == "xyz" and self.xyz is not None:
            return "xyz:" + "/".join(_fmt(v) for v in self.xyz)
        if k == "bearing":
            return f"bearing:{_fmt(self.bearing_deg or 0)}" + (f"/{_fmt(self.distance)}" if self.distance is not None else "")
        if k == "pixel" and self.pixel is not None:
            return f"px:{_fmt(self.pixel[0])}/{_fmt(self.pixel[1])}" + (f"@{self.image}" if self.image else "")
        return k

    def check(self) -> "TargetRef":
        k = self.kind
        if k == "landmark" and not (self.landmark and re.match(r"^L\d{1,2}$", self.landmark)):
            raise DslError(f"landmark target needs L<n>, got {self.landmark!r}")
        if k == "spot" and not (self.spot and re.match(r"^t\d{1,2}$", self.spot)):
            raise DslError(f"spot target needs t<n>, got {self.spot!r}")
        if k == "mark" and not (self.mark and _MARK_RE.match(self.mark)):
            raise DslError(f"mark target needs A..H, got {self.mark!r}")
        if k == "cell" and not (self.cell and _CELL_RE.match(self.cell)):
            raise DslError(f"cell target needs a1..h4, got {self.cell!r}")
        if k == "xyz" and (self.xyz is None or not all(_finite(v) and abs(v) <= 3.0e7 for v in self.xyz)):
            raise DslError("xyz target needs 3 finite F3 numbers")
        if k == "bearing" and (self.bearing_deg is None or not _finite(self.bearing_deg) or not -180.0 <= self.bearing_deg <= 180.0):
            raise DslError("bearing target needs a yaw in -180..180")
        if self.distance is not None and (not _finite(self.distance) or not 0 < self.distance <= 512):
            raise DslError("target distance must be in (0, 512]")
        if k == "pixel" and (self.pixel is None or not all(_finite(v) and v >= 0 for v in self.pixel)):
            raise DslError("pixel target needs two non-negative numbers")
        return self


def _fmt(v: float | None) -> str:
    if v is None:
        return "?"
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _num(tok: str, what: str) -> float:
    t = tok.strip().lower().rstrip("sb")  # unit suffixes: 6s, 2b
    try:
        v = float(t)
    except ValueError as exc:
        raise DslError(f"{what}: {tok!r} is not a number") from exc
    if not math.isfinite(v):
        raise DslError(f"{what}: {tok!r} is not finite")
    return v


def parse_target(tok: str) -> TargetRef:
    t = tok.strip()
    if re.match(r"^L\d{1,2}$", t):
        return TargetRef(kind="landmark", landmark=t).check()
    if t.startswith("landmark:"):
        return TargetRef(kind="landmark", landmark=t.split(":", 1)[1]).check()
    if re.match(r"^t\d{1,2}$", t):
        return TargetRef(kind="spot", spot=t).check()
    if ":" not in t:
        raise DslError(f"bad target {tok!r} (L3, spot:t0, mark:C, cell:e2, xyz:X/Y/Z, bearing:YAW/DIST)")
    kind, rest = t.split(":", 1)
    if kind == "spot":
        return TargetRef(kind="spot", spot=rest).check()
    if kind == "mark":
        return TargetRef(kind="mark", mark=rest.upper()).check()
    if kind == "cell":
        return TargetRef(kind="cell", cell=rest.lower()).check()
    if kind == "xyz":
        parts = rest.split("/")
        if len(parts) != 3:
            raise DslError(f"xyz target needs X/Y/Z, got {rest!r}")
        return TargetRef(kind="xyz", xyz=tuple(_num(p, "xyz") for p in parts)).check()  # type: ignore[arg-type]
    if kind == "bearing":
        parts = rest.split("/")
        if len(parts) not in (1, 2):
            raise DslError(f"bearing target needs YAW[/DIST], got {rest!r}")
        return TargetRef(kind="bearing", bearing_deg=_num(parts[0], "bearing"), distance=_num(parts[1], "distance") if len(parts) == 2 else None).check()
    if kind == "px":
        img = 0
        if "@" in rest:
            rest, im = rest.split("@", 1)
            img = int(_num(im, "image"))
        parts = rest.split("/")
        if len(parts) != 2:
            raise DslError(f"pixel target needs U/V, got {rest!r}")
        return TargetRef(kind="pixel", pixel=(_num(parts[0], "u"), _num(parts[1], "v")), image=img).check()
    raise DslError(f"unknown target kind {kind!r}")


# --- guards and expectations --------------------------------------------------------------------------------------

GuardKind = Literal[
    "health_below", "hunger_at_most", "hostile_within", "no_progress", "outside_radius",
    "y_below", "y_above", "took_damage", "air_below", "night", "item_at_least",
]
GUARD_ARGS: dict[str, tuple[str, ...]] = {
    "health_below": ("hp",),
    "hunger_at_most": ("n",),
    "hostile_within": ("cls", "blocks"),
    "no_progress": ("seconds", "blocks"),
    "outside_radius": ("center", "blocks"),
    "y_below": ("y",),
    "y_above": ("y",),
    "took_damage": ("hp",),
    "air_below": ("n",),
    "night": (),
    "item_at_least": ("item", "n"),
}


class Guard(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    guard: GuardKind
    effect: Literal["fail", "done"] = "fail"
    hp: float | None = None
    n: int | None = None
    cls: str | None = None
    blocks: float | None = None
    seconds: float | None = None
    y: float | None = None
    item: str | None = None
    center: TargetRef | None = None

    def clause(self) -> str:
        vals = []
        for a in GUARD_ARGS[self.guard]:
            v = getattr(self, a)
            if a == "seconds":
                vals.append(f"{_fmt(v)}s")
            elif a == "blocks":
                vals.append(f"{_fmt(v)}b")
            elif a == "center":
                vals.append(v.clause() if v is not None else "?")
            elif isinstance(v, float):
                vals.append(_fmt(v))
            else:
                vals.append(str(v))
        body = f"({','.join(vals)})" if vals else ""
        return f"{self.guard}{body}" + (":done" if self.effect == "done" else "")

    def check(self) -> "Guard":
        for a in GUARD_ARGS[self.guard]:
            v = getattr(self, a)
            if v is None:
                raise DslError(f"guard {self.guard} needs {a}")
            if isinstance(v, float) and not math.isfinite(v):
                raise DslError(f"guard {self.guard}: {a} is not finite")
        if self.effect == "done" and self.guard != "item_at_least":
            raise DslError(f"effect done is only for item_at_least, not {self.guard}")
        if self.hp is not None and not 0 < self.hp <= 20:
            raise DslError(f"guard {self.guard}: hp must be in (0, 20]")
        if self.n is not None and not 0 <= self.n <= 2304:
            raise DslError(f"guard {self.guard}: n out of range")
        if self.blocks is not None and not 0 < self.blocks <= 512:
            raise DslError(f"guard {self.guard}: blocks must be in (0, 512]")
        if self.seconds is not None and not 1 <= self.seconds <= 300:
            raise DslError(f"guard {self.guard}: seconds must be in [1, 300]")
        if self.y is not None and not -64 <= self.y <= 320:
            raise DslError(f"guard {self.guard}: y out of range")
        if self.cls is not None and not re.match(r"^[a-z_.:]{2,48}$", self.cls):
            raise DslError(f"guard {self.guard}: bad class {self.cls!r}")
        return self


ExpectKind = Literal["has_item", "near", "dimension", "targeting", "milestone", "y_between", "landmark_recorded", "fields_ok"]
EXPECT_ARGS: dict[str, tuple[str, ...]] = {
    "has_item": ("item", "n"),
    "near": ("target", "blocks"),
    "dimension": ("dimension",),
    "targeting": ("block",),
    "milestone": ("milestone",),
    "y_between": ("lo", "hi"),
    "landmark_recorded": ("kind",),
    "fields_ok": ("fields",),
}


class Expect(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expect: ExpectKind
    item: str | None = None
    n: int | None = None
    target: TargetRef | None = None
    blocks: float | None = None
    dimension: str | None = None
    block: str | None = None
    milestone: str | None = None
    lo: float | None = None
    hi: float | None = None
    kind: str | None = None
    fields: tuple[str, ...] | None = None

    def clause(self) -> str:
        vals = []
        for a in EXPECT_ARGS[self.expect]:
            v = getattr(self, a)
            if a == "target":
                vals.append(v.clause() if v is not None else "?")
            elif a == "fields":
                vals.append(",".join(v or ()))
            elif isinstance(v, float):
                vals.append(_fmt(v))
            else:
                vals.append(str(v))
        return f"{self.expect}({','.join(vals)})"

    def check(self) -> "Expect":
        for a in EXPECT_ARGS[self.expect]:
            if getattr(self, a) is None:
                raise DslError(f"expect {self.expect} needs {a}")
        if self.n is not None and not 1 <= self.n <= 2304:
            raise DslError(f"expect {self.expect}: n out of range")
        if self.blocks is not None and not 0 < self.blocks <= 128:
            raise DslError(f"expect {self.expect}: blocks must be in (0, 128]")
        if self.lo is not None and self.hi is not None and not (-64 <= self.lo <= self.hi <= 320):
            raise DslError("expect y_between: need -64 <= lo <= hi <= 320")
        if self.fields is not None and (not self.fields or any(f not in ("f3", "vitals", "inventory") for f in self.fields)):
            raise DslError("expect fields_ok: fields from f3, vitals, inventory")
        return self


_CALL_RE = re.compile(r"^([a-z_]+)(?:\((.*)\))?(?::(done|fail))?$")


def _split_args(body: str | None) -> list[str]:
    if body is None or not body.strip():
        return []
    return [p.strip() for p in body.split(",")]


def parse_guard(text: str) -> Guard:
    m = _CALL_RE.match(str(text).strip())
    if not m:
        raise DslError(f"bad guard clause {text!r}")
    name, body, effect = m.group(1), m.group(2), m.group(3) or "fail"
    if name not in GUARD_ARGS:
        raise DslError(f"unknown guard {name!r} (known: {', '.join(GUARD_ARGS)})")
    want = GUARD_ARGS[name]
    args = _split_args(body)
    if len(args) != len(want):
        raise DslError(f"guard {name} takes {len(want)} argument(s) ({', '.join(want) or 'none'}), got {len(args)}")
    kw: dict[str, Any] = {"guard": name, "effect": effect}
    for a, tok in zip(want, args):
        if a in ("hp", "blocks", "seconds", "y"):
            kw[a] = _num(tok, f"{name}.{a}")
        elif a == "n":
            v = _num(tok, f"{name}.n")
            if not float(v).is_integer():
                raise DslError(f"{name}.n must be an integer")
            kw[a] = int(v)
        elif a == "item":
            kw[a] = norm_item(tok)
        elif a == "cls":
            kw[a] = tok.strip().lower()
        elif a == "center":
            kw[a] = parse_target(tok)
    return Guard(**kw).check()


def parse_expect(text: str) -> Expect:
    raw = str(text).strip()
    m = re.match(r"^([a-z_]+)\((.*)\)$", raw)
    if not m:
        raise DslError(f"bad expect clause {text!r}")
    name, body = m.group(1), m.group(2)
    if name not in EXPECT_ARGS:
        raise DslError(f"unknown expect {name!r} (known: {', '.join(EXPECT_ARGS)})")
    want = EXPECT_ARGS[name]
    if name == "fields_ok":
        return Expect(expect="fields_ok", fields=tuple(p.strip() for p in body.split(",") if p.strip())).check()
    args = _split_args(body)
    if len(args) != len(want):
        raise DslError(f"expect {name} takes {len(want)} argument(s) ({', '.join(want)}), got {len(args)}")
    kw: dict[str, Any] = {"expect": name}
    for a, tok in zip(want, args):
        if a in ("blocks", "lo", "hi"):
            kw[a] = _num(tok, f"{name}.{a}")
        elif a == "n":
            v = _num(tok, f"{name}.n")
            if not float(v).is_integer():
                raise DslError(f"{name}.n must be an integer")
            kw[a] = int(v)
        elif a == "item":
            kw[a] = norm_item(tok)
        elif a == "block":
            kw[a] = norm_item(tok)
        elif a == "target":
            kw[a] = parse_target(tok)
        elif a == "dimension":
            kw[a] = norm_dimension(tok)
        elif a in ("milestone", "kind"):
            if not re.match(r"^[a-z0-9_.]{2,64}$", tok):
                raise DslError(f"{name}: bad id {tok!r}")
            kw[a] = tok
    return Expect(**kw).check()


# --- ops ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Arg:
    kind: Literal["num", "int", "bool", "item", "items", "target", "enum", "word", "fields", "box", "slots"]
    required: bool = False
    default: Any = None
    lo: float | None = None
    hi: float | None = None
    choices: tuple[str, ...] = ()


GUARDS_ALL = frozenset(GUARD_ARGS)
GUARDS_STATIONARY = GUARDS_ALL - {"no_progress", "outside_radius"}
GUARDS_COUNT = GUARDS_ALL  # no_progress means count progress on these ops ([R8])
GUARDS_GUI = frozenset({"health_below", "took_damage", "hostile_within", "item_at_least"})


@dataclass(frozen=True)
class OpSpec:
    name: str
    summary: str
    args: dict[str, Arg] = field(default_factory=dict)
    budget: tuple[float, float] = (60.0, 300.0)  # IGT seconds default / max
    risky: str | None = None  # None | "yes" | "opus" | condition name resolved by the compiler
    optional: bool = False  # on_fail: skip allowed
    guards: frozenset[str] = GUARDS_ALL
    default_guards: tuple[str, ...] = ()
    progress: Literal["position", "count", "none"] = "none"
    watch: bool = False  # glance-eligible mid-step (movement / long loops)
    compiles: str = ""
    expect_doc: str = ""
    needs: tuple[str, ...] = ()  # perception the op cannot work without (see :func:`unavailable_ops`)


_T = Arg("target", required=True)
_MOVE_GUARD = ("no_progress(8s,2b)",)

OPS: dict[str, OpSpec] = {
    o.name: o
    for o in (
        OpSpec("goto", "walk to a target", {"target": _T, "tol": Arg("num", default=2.0, lo=0.5, hi=16)}, (60, 300), risky="nether", default_guards=_MOVE_GUARD, progress="position", watch=True,
               compiles="overworld.walk_to {x,z,tol} / nether.travel {x,z,stop_blocks}", expect_doc="near(target, tol+1)"),
        OpSpec("walk_bearing", "walk N blocks along an absolute F3 yaw", {"yaw_deg": Arg("num", True, lo=-180, hi=180), "blocks": Arg("num", True, lo=1, hi=64)}, (30, 120), default_guards=_MOVE_GUARD, progress="position", watch=True,
               compiles="overworld.walk_to to the computed x,z", expect_doc="near(end point, 3)"),
        OpSpec("approach", "walk to a seen target and face it", {"target": _T, "stop_within": Arg("num", default=3.0, lo=1, hi=8), "expect_block": Arg("item")}, (30, 120), default_guards=_MOVE_GUARD, progress="position", watch=True,
               compiles="overworld.walk_to toward the target, then commander.look_verify (F3 targeted block)", expect_doc="near(target, stop_within+1); targeting(expect_block) if given"),
        OpSpec("look_around", "turn through 4 or 8 views (information only: the program then needs another planning call, so use it only to choose between places, never before gather or craft)", {"views": Arg("int", default=4, choices=("4", "8")), "pitch": Arg("num", default=10.0, lo=-30, hi=60)}, (5, 15), optional=True, guards=GUARDS_STATIONARY,
               compiles="commander.survey", expect_doc="none"),
        OpSpec("spawn_survey", "the spawn structure survey", {}, (30, 60), optional=True, guards=GUARDS_STATIONARY, compiles="overworld.spawn_survey", expect_doc="landmark_recorded(any) when something is seen", needs=("detections",)),
        OpSpec("gather", "collect N of an item (trees, blocks); it scans the view and walks exploration legs by itself when nothing is in sight", {"item": Arg("item", True), "count": Arg("int", True, lo=1, hi=64)}, (60, 300), guards=GUARDS_COUNT, default_guards=("no_progress(20s,1b)",), progress="count", watch=True,
               compiles="overworld.gather {item,count}", expect_doc="has_item(item, count)"),
        OpSpec("mine_down", "staircase down to a Y band (never straight down)", {"target_y_min": Arg("int", default=55, lo=-60, hi=120), "target_y_max": Arg("int", default=62, lo=-60, hi=120), "heading": Arg("num", lo=-180, hi=180), "mine_ores": Arg("bool", default=False)}, (60, 400), risky="yes", guards=GUARDS_COUNT, default_guards=("no_progress(20s,1b)",), progress="count", watch=True,
               compiles="overworld.staircase_down", expect_doc="y_between(target_y_min, target_y_max)"),
        OpSpec("tunnel", "dig a 1x2 tunnel N blocks along a yaw", {"heading": Arg("num", True, lo=-180, hi=180), "n": Arg("int", True, lo=1, hi=64)}, (60, 240), default_guards=_MOVE_GUARD, progress="position", watch=True,
               compiles="commander.tunnel_1x2 (motor.tunnel_1x2) / commander.tunnel (motor.tunnel)", expect_doc="near(end point, 3)"),
        OpSpec("craft", "craft items (table / furnace planned by the goal graph; gather=true also collects missing logs / cobblestone)", {"items": Arg("items", True), "gather": Arg("bool", default=False)}, (120, 300), guards=GUARDS_GUI,
               compiles="overworld.craft_kit {items, gather}", expect_doc="has_item per item"),
        OpSpec("smelt", "smelt to get N of an output item", {"item": Arg("item", True), "n": Arg("int", True, lo=1, hi=64)}, (60, 300), guards=GUARDS_GUI,
               compiles="overworld.craft_kit {items:{item:n}}", expect_doc="has_item(item, n)"),
        OpSpec("place", "place a block at a cell", {"block": Arg("item", True), "target": _T, "face": Arg("enum", choices=("up", "down", "north", "south", "east", "west"))}, (15, 30), guards=GUARDS_STATIONARY,
               compiles="commander.place (motor.place_block)", expect_doc="targeting(block)"),
        OpSpec("bucket", "fill / pour / scoop with a bucket", {"action": Arg("enum", True, choices=("fill", "pour", "scoop")), "fluid": Arg("enum", True, choices=("water", "lava"))}, (10, 30), risky="lava_bucket", guards=GUARDS_STATIONARY,
               compiles="commander.select (motor.select_item) + commander.use (motor.use_item)", expect_doc="has_item(<fluid>_bucket or bucket)"),
        OpSpec("eat", "eat until a hunger level", {"target_hunger": Arg("int", lo=1, hi=20)}, (10, 40), optional=True, guards=GUARDS_GUI, compiles="survival.eat", expect_doc="none"),
        OpSpec("loot", "loot a structure", {"structure": Arg("enum", True, choices=("village", "shipwreck", "ruined_portal", "buried_treasure"))}, (120, 600), optional=True, compiles="overworld.loot_village / loot_shipwreck / ruined_portal_look / buried_treasure", expect_doc="none"),
        OpSpec("golem", "pillar beside an iron golem and kill it", {}, (90, 300), risky="yes", guards=GUARDS_STATIONARY, compiles="overworld.golem_pillar, overworld.kill_golem", expect_doc="has_item(iron_ingot, 3)"),
        OpSpec("find_lava", "find a lava pool (surface or cave)", {"cave": Arg("bool", default=False)}, (60, 300), progress="position", watch=True, compiles="portal.find_lava", expect_doc="landmark_recorded(lava_pool)"),
        OpSpec("build_portal", "prepare the lava pool and cast the frame", {}, (180, 600), risky="yes", guards=GUARDS_STATIONARY, compiles="portal.prepare_pool, portal.cast", expect_doc="milestone(portal.frame_cast)"),
        OpSpec("light_portal", "light the cast portal", {}, (10, 40), risky="yes", guards=GUARDS_STATIONARY, compiles="portal.light", expect_doc="milestone(portal.lit)"),
        OpSpec("set_base", "respawn point and spare kit at the portal", {"respawn": Arg("bool", default=True), "spare_kit": Arg("bool", default=True)}, (60, 240), guards=GUARDS_STATIONARY, compiles="portal.set_base", expect_doc="none"),
        OpSpec("enter_portal", "walk into a lit portal and wait for the dimension change", {"target": Arg("target")}, (15, 60), risky="opus_first", default_guards=_MOVE_GUARD, progress="position",
               compiles="commander.enter_portal", expect_doc="dimension(other side)"),
        OpSpec("nether_arrival", "secure the Nether arrival", {}, (30, 120), guards=GUARDS_STATIONARY, compiles="nether.arrival", expect_doc="none"),
        OpSpec("find_structure", "search for a bastion / fortress", {"want": Arg("enum", default="any", choices=("bastion", "fortress", "any"))}, (120, 900), risky="yes", progress="position", watch=True, compiles="nether.structure_search", expect_doc="landmark_recorded(<want>)"),
        OpSpec("classify_bastion", "classify the bastion type", {}, (30, 120), guards=GUARDS_STATIONARY, compiles="nether.bastion_classify", expect_doc="none"),
        OpSpec("gold_boots", "get and wear gold boots", {}, (30, 180), guards=GUARDS_STATIONARY, compiles="nether.gold_boots", expect_doc="milestone(nether.gold_boots_on)"),
        OpSpec("bastion_gold", "loot bastion gold", {"route": Arg("enum", default="reachable", choices=("reachable", "bridge"))}, (120, 600), risky="yes", guards=GUARDS_STATIONARY, compiles="nether.reachable_gold / nether.bridge_chalice", expect_doc="has_item(gold_ingot, 1)"),
        OpSpec("barter", "barter gold for pearls in a booth", {"target_pearls": Arg("int", default=12, lo=1, hi=32)}, (300, 1200), risky="yes", guards=GUARDS_STATIONARY, compiles="nether.booth_barter", expect_doc="has_item(ender_pearl, target_pearls)"),
        OpSpec("pearls_endermen", "hunt endermen for pearls", {"target_pearls": Arg("int", default=12, lo=1, hi=32)}, (300, 1200), risky="yes", guards=GUARDS_STATIONARY, compiles="nether.enderman_cell_hunt / overworld.enderman_cell_hunt", expect_doc="has_item(ender_pearl, target_pearls)"),
        OpSpec("blaze_rods", "approach the fortress and farm rods from a bunker", {"target_rods": Arg("int", default=7, lo=1, hi=16)}, (300, 1500), risky="yes", guards=GUARDS_STATIONARY, compiles="nether.fortress_approach, nether.spawner_bunker", expect_doc="has_item(blaze_rod, target_rods)"),
        OpSpec("bank", "bank objectives at the respawn point", {}, (60, 300), guards=GUARDS_STATIONARY, compiles="nether.bank_at_portal / survival.bank_objectives", expect_doc="none"),
        OpSpec("exit_nether", "return through the home portal", {}, (60, 300), risky="yes", progress="position", compiles="nether.exit_home_portal", expect_doc="dimension(overworld)"),
        OpSpec("craft_eyes", "craft eyes of ender", {"target": Arg("int", default=12, lo=1, hi=16)}, (30, 60), guards=GUARDS_GUI, compiles="endgame.craft_eyes", expect_doc="has_item(ender_eye, target)"),
        OpSpec("triangulate", "throw eyes and triangulate the stronghold", {}, (600, 2400), progress="position", compiles="endgame.triangulate", expect_doc="landmark_recorded(stronghold_estimate)"),
        OpSpec("dig_to_stronghold", "dig down at the estimate", {"x": Arg("num", True), "z": Arg("num", True)}, (300, 600), risky="yes", guards=GUARDS_COUNT, compiles="endgame.dig_to_stronghold", expect_doc="y_between(-64, 50)"),
        OpSpec("stronghold_search", "search the stronghold for the portal room", {}, (300, 1200), progress="position", compiles="endgame.stronghold_dfs", expect_doc="landmark_recorded(portal_room)"),
        OpSpec("portal_room", "prepare the portal room (and enter)", {"enter": Arg("bool", default=True)}, (300, 600), risky="opus", guards=GUARDS_STATIONARY, compiles="endgame.portal_room", expect_doc="none"),
        OpSpec("end_arrival", "secure the End arrival and reach the island", {}, (120, 480), risky="opus", guards=GUARDS_STATIONARY, compiles="endgame.end_arrival", expect_doc="milestone(end.inside_ring)"),
        OpSpec("crystals", "shoot the end crystals", {}, (300, 600), risky="yes", guards=GUARDS_STATIONARY, compiles="endgame.shoot_crystals", expect_doc="milestone(dragon.crystals_cleared)"),
        OpSpec("dragon", "kill the perched dragon", {"mode": Arg("enum", default="melee", choices=("melee", "bed"))}, (300, 600), risky="dragon", guards=GUARDS_STATIONARY, compiles="endgame.first_perch_watch, endgame.perch_melee / perch_bed", expect_doc="milestone(dragon.killed)"),
        OpSpec("exit_end", "enter the exit portal", {}, (20, 120), guards=GUARDS_STATIONARY, compiles="endgame.exit_portal", expect_doc="none"),
        OpSpec("shelter", "seal in (optionally sleep / eat)", {"mode": Arg("enum", default="seal", choices=("seal", "sleep", "seal_and_eat"))}, (60, 360), guards=GUARDS_GUI, compiles="survival.seal_in / sleep_or_seal_in / seal_and_eat", expect_doc="none"),
        OpSpec("retreat", "evade a threat", {"from_cls": Arg("word")}, (15, 60), guards=GUARDS_STATIONARY, compiles="survival.evade_threat", expect_doc="none"),
        OpSpec("fight", "fight one threat", {"target_cls": Arg("word", True), "bearing": Arg("num", lo=-180, hi=180)}, (30, 120), risky="yes", guards=GUARDS_STATIONARY, compiles="survival.fight_threat", expect_doc="none"),
        OpSpec("pillar", "pillar up N blocks", {"n": Arg("int", True, lo=1, hi=20), "block": Arg("item")}, (10, 40), risky="pillar", guards=GUARDS_STATIONARY, compiles="commander.pillar (motor.pillar_up)", expect_doc="y_between(y+n-1, y+n+1)"),
        OpSpec("wait", "stand still (sneaking), all guards active", {"seconds": Arg("num", default=10.0, lo=1, hi=30), "until": Arg("enum", choices=("day",))}, (10, 30), optional=True, guards=GUARDS_STATIONARY, compiles="commander.wait", expect_doc="none"),
        # 5 s default (live 2026-10-13: at 2 s motor.read_full_inventory was cut at 41 ticks and left the inventory open)
        OpSpec("reread", "re-read suspect fields (cheap)", {"fields": Arg("fields", default=("inventory",))}, (10, 20), optional=True, guards=GUARDS_GUI, compiles="commander.reread (motor.read_full_inventory + a fresh capture)", expect_doc="fields_ok(fields)"),
        OpSpec("use_skill", "any registered non-motor, non-reflex skill: skill=<name> then its params as key=value", {"skill": Arg("word", True)}, (60, 3600), compiles="<skill> (budget capped by the skill's max)", expect_doc="none"),
    )
}
OP_NAMES: tuple[str, ...] = tuple(OPS)


DEFAULT_MIN_CONFIDENCE = 0.8
"""``RiskPolicy.min_perception_confidence`` default: the floor skills read their channels at."""


def unavailable_ops(view: Any, min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> dict[str, str]:
    """Ops whose ``needs`` the view cannot meet now, with the reason (op -> reason).

    ``detections``: the detection channel read at or above the skills' confidence floor. Without trained
    detector weights the channel is classical CV at confidence 0.5, so the spawn survey fails "perception
    unknown" within seconds of every spawn (live S1 2026-10-07: planned first in every attempt). Never
    raises; an unreadable view makes nothing unavailable."""
    out: dict[str, str] = {}
    try:
        r = view.detections
        if r.value_or_none(min_confidence) is None:
            conf = float(getattr(r, "confidence", 0.0) or 0.0)
            st = getattr(getattr(r, "status", None), "value", "?")
            why = f"needs the detection channel at conf >= {min_confidence:.2f}; it reads {st} at conf {conf:.2f}"
            if "not configured" in str(getattr(r, "detail", "") or ""):
                why += " (no trained detector weights)"
            for name, spec in OPS.items():
                if "detections" in spec.needs:
                    out[name] = why
    except Exception:  # noqa: BLE001 - a packet / compile helper never breaks a decision
        return {}
    return out
SAFETY_OPS = frozenset({"eat", "shelter", "retreat", "reread", "look_around", "wait", "fight"})
"""Ops that never need to name a strategy sub-goal ([R10])."""


def _parse_items(tok: str) -> tuple[tuple[str, int], ...]:
    out: list[tuple[str, int]] = []
    for part in tok.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part and not part.startswith("minecraft:") or part.count(":") >= 2:
            name, n = part.rsplit(":", 1)
        else:
            name, n = part, "1"
        cnt = _num(n, "items")
        if not float(cnt).is_integer() or not 1 <= cnt <= 64:
            raise DslError(f"items: count for {name!r} must be an integer 1..64")
        out.append((norm_item(name), int(cnt)))
    if not out:
        raise DslError("items: at least one item")
    return tuple(out)


def _coerce(op: str, key: str, a: Arg, tok: str) -> Any:
    what = f"{op}.{key}"
    if a.kind in ("num", "int"):
        v = _num(tok, what)
        if a.kind == "int":
            if not float(v).is_integer():
                raise DslError(f"{what} must be an integer")
            v = int(v)
        if a.lo is not None and v < a.lo or a.hi is not None and v > a.hi:
            raise DslError(f"{what}={tok} out of range [{a.lo}, {a.hi}]")
        if a.choices and str(v) not in a.choices:
            raise DslError(f"{what} must be one of {', '.join(a.choices)}")
        return v
    if a.kind == "bool":
        t = tok.strip().lower()
        if t not in ("true", "false"):
            raise DslError(f"{what} must be true or false")
        return t == "true"
    if a.kind == "item":
        return norm_item(tok)
    if a.kind == "items":
        return _parse_items(tok)
    if a.kind == "target":
        return parse_target(tok)
    if a.kind == "enum":
        t = tok.strip().lower()
        if t not in a.choices:
            raise DslError(f"{what} must be one of {', '.join(a.choices)}")
        return t
    if a.kind == "box":  # U0/V0/U1/V1 image pixels (fight box=)
        t = tok.strip()
        if not re.match(r"^\d+(\.\d+)?(/\d+(\.\d+)?){3}$", t):
            raise DslError(f"{what}: a box is U0/V0/U1/V1 (image 0 pixels), got {tok!r}")
        return t
    if a.kind == "fields":
        fs = tuple(f.strip() for f in tok.split(",") if f.strip())
        if not fs or any(f not in ("f3", "vitals", "inventory") for f in fs):
            raise DslError(f"{what}: fields from f3, vitals, inventory")
        return fs
    if a.kind == "slots":
        # hotbar slots 1-9 as a list: "2,4,5,8", "2/4/5/8", "2 4 5 8" or a JSON list (live 2026-11-07 END-29: as a "word"
        # every form was refused, "bad word '2,4,5'", and at its first perch the pilot dropped the slots it had been told
        # to name)
        t = re.sub(r"[\[\]\s/;]+", ",", tok.strip()).strip(",")
        parts = [x for x in t.split(",") if x]
        if not parts or any(not re.match(r"^[1-9]$", x) for x in parts):
            raise DslError(f"{what}: hotbar slots 1-9 such as 2,4,5,8, got {tok!r}")
        return ",".join(parts)
    t = tok.strip()
    if not re.match(r"^[a-z0-9_.:#]{1,64}$", t):
        raise DslError(f"{what}: bad word {tok!r}")
    return t


_SCALAR = re.compile(r"^-?\d+(\.\d+)?$")


def _free_value(tok: str) -> Any:
    t = tok.strip()
    if t in ("true", "false"):
        return t == "true"
    if _SCALAR.match(t):
        v = float(t)
        return int(v) if v.is_integer() and "." not in t else v
    if t.startswith("{") or t.startswith("["):
        try:
            return json.loads(t, parse_constant=_reject_constant)
        except ValueError as exc:
            raise DslError(f"bad JSON value {tok!r}") from exc
    if t == "null":
        return None
    return t


def parse_args(op: str, text: str | dict[str, Any] | None) -> dict[str, Any]:
    """The op's arguments from a clause string (compact form) or a JSON object (typed form)."""
    spec = OPS.get(op)
    if spec is None:
        raise DslError(f"unknown op {op!r}")
    raw: dict[str, str | Any] = {}
    if isinstance(text, dict):
        raw = dict(text)
    elif text:
        for tok in str(text).split():
            if "=" not in tok:
                raise DslError(f"{op}: argument {tok!r} is not key=value")
            k, v = tok.split("=", 1)
            if not re.match(r"^[a-z_][a-z0-9_]*$", k):
                raise DslError(f"{op}: bad argument name {k!r}")
            if k in raw:
                raise DslError(f"{op}: argument {k} given twice")
            raw[k] = v
    out: dict[str, Any] = {}
    if op == "use_skill":
        skill = raw.pop("skill", None)
        if not isinstance(skill, str) or not re.match(r"^[a-z_]+\.[a-z0-9_]+$", skill):
            raise DslError("use_skill needs skill=<namespace.name>")
        params = raw.pop("params", None)
        free: dict[str, Any] = {}
        if isinstance(params, dict):
            free.update(params)
        elif isinstance(params, str):
            v = _free_value(params)
            if not isinstance(v, dict):
                raise DslError("use_skill params= must be a JSON object")
            free.update(v)
        for k, v in raw.items():
            free[k] = _free_value(v) if isinstance(v, str) else v
        return {"skill": skill, "params": free}
    for k, v in raw.items():
        a = spec.args.get(k)
        if a is None:
            raise DslError(f"{op}: unknown argument {k!r} (takes {', '.join(spec.args) or 'none'})")
        if isinstance(v, str):
            out[k] = _coerce(op, k, a, v)
        elif a.kind == "items" and isinstance(v, (dict, list)):
            pairs = v.items() if isinstance(v, dict) else [tuple(p) if isinstance(p, (list, tuple)) else (p, 1) for p in v]
            out[k] = _parse_items(",".join(f"{i}:{n}" for i, n in pairs))
        elif a.kind in ("fields", "slots") and isinstance(v, list):
            out[k] = _coerce(op, k, a, ",".join(map(str, v)))
        else:
            out[k] = _coerce(op, k, a, json.dumps(v) if isinstance(v, (dict, list)) else str(v).lower() if isinstance(v, bool) else str(v))
    for k, a in spec.args.items():
        if k not in out:
            if a.required:
                raise DslError(f"{op}: missing argument {k}")
            if a.default is not None:
                out[k] = a.default
    if op == "mine_down" and out["target_y_min"] > out["target_y_max"]:
        raise DslError("mine_down: target_y_min > target_y_max")
    return out


def format_args(op: str, args: dict[str, Any]) -> str:
    """Compact clause text of parsed args (logs and prompts)."""
    parts = []
    for k, v in args.items():
        if isinstance(v, TargetRef):
            parts.append(f"{k}={v.clause()}")
        elif k == "items" and isinstance(v, tuple):
            parts.append(f"{k}=" + ",".join(f"{i.removeprefix('minecraft:')}:{n}" for i, n in v))
        elif isinstance(v, tuple):
            parts.append(f"{k}=" + ",".join(map(str, v)))
        elif isinstance(v, dict):
            parts.append(f"{k}={json.dumps(v, sort_keys=True, separators=(',', ':'))}")
        elif isinstance(v, str):
            parts.append(f"{k}={v.removeprefix('minecraft:')}")
        elif isinstance(v, bool):
            parts.append(f"{k}={'true' if v else 'false'}")
        elif isinstance(v, float):
            parts.append(f"{k}={_fmt(v)}")
        else:
            parts.append(f"{k}={v}")
    return " ".join(parts)


# --- the program ------------------------------------------------------------------------------------------------


class Step(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    op: str
    args: dict[str, Any] = Field(default_factory=dict)
    why: str = ""
    budget_s: float
    guards: tuple[Guard, ...] = ()
    expect: tuple[Expect, ...] = ()
    on_fail: Literal["replan", "skip", "stop"] = "replan"
    serves: str | None = None
    inserted_by: str | None = None  # "critic:<precondition>" / "verify:reread" (code-inserted steps)

    def short(self) -> str:
        return f"{self.op} {format_args(self.op, self.args)}".strip()


class LandmarkProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    kind: str
    target: TargetRef


class Strategy(BaseModel):
    """[R10] the per-phase plan of record (written only by an Opus call)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: str
    subgoals: tuple[tuple[str, float | None], ...] = ()  # (name, IGT deadline s from now or None)
    reason: str = ""


class Program(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    intent: str
    confidence: float
    escalate: bool = False
    strategy_change: bool = False
    strategy: Strategy | None = None
    landmarks: tuple[LandmarkProposal, ...] = ()
    replan_if: tuple[Guard, ...] = ()
    steps: tuple[Step, ...]
    tree: tuple[TreeOp, ...] = ()  # objective-tree edit ops (flag commander.objective_tree; always () when off)


@dataclass
class ParseResult:
    program: Program | None
    errors: list[str]
    form: str
    raw: Any = None
    warnings: list[str] = field(default_factory=list)  # safe coercions applied (logged, never a repair round)

    @property
    def ok(self) -> bool:
        return self.program is not None and not self.errors


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name} is not allowed")


def load_json(text: str) -> Any:
    """Strict JSON (NaN / Infinity rejected). The one lossless repair: a fenced block or the
    outermost ``{...}`` of a prose-wrapped answer."""
    t = (text or "").strip()
    cands = [t]
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.DOTALL)
    if m:
        cands.append(m.group(1))
    i, j = t.find("{"), t.rfind("}")
    if 0 <= i < j:
        cands.append(t[i : j + 1])
    last: Exception | None = None
    for c in cands:
        try:
            return json.loads(c, parse_constant=_reject_constant)
        except ValueError as exc:
            last = exc
    raise DslError(f"not a JSON object: {last}")


def _req(obj: dict[str, Any], key: str, types: tuple[type, ...], where: str, errors: list[str], *, nullable: bool = False) -> Any:
    if key not in obj:
        errors.append(f"{where}: missing {key}")
        return None
    v = obj[key]
    if v is None and nullable:
        return None
    if isinstance(v, bool) and bool not in types:
        errors.append(f"{where}.{key}: wrong type")
        return None
    if not isinstance(v, types):
        errors.append(f"{where}.{key}: expected {'/'.join(t.__name__ for t in types)}")
        return None
    if isinstance(v, float) and not math.isfinite(v):
        errors.append(f"{where}.{key}: not finite")
        return None
    return v


def _target_obj(o: Any, where: str) -> TargetRef:
    if not isinstance(o, dict):
        raise DslError(f"{where}: target must be an object")
    kw = {k: v for k, v in o.items() if v is not None}
    for k in ("xyz", "pixel"):
        if k in kw:
            kw[k] = tuple(kw[k])
    try:
        return TargetRef(**kw).check()
    except DslError:
        raise
    except Exception as exc:  # pydantic ValidationError
        raise DslError(f"{where}: bad target ({str(exc).splitlines()[0]})") from exc


def _guard_any(g: Any, form: str, where: str) -> Guard:
    if form == "compact" or isinstance(g, str):
        if not isinstance(g, str):
            raise DslError(f"{where}: guard must be a clause string")
        return parse_guard(g)
    if not isinstance(g, dict):
        raise DslError(f"{where}: guard must be an object")
    kw = {k: v for k, v in g.items() if v is not None}
    if "center" in kw:
        kw["center"] = _target_obj(kw["center"], where)
    if "item" in kw:
        kw["item"] = norm_item(kw["item"])
    try:
        return Guard(**kw).check()
    except DslError:
        raise
    except Exception as exc:
        raise DslError(f"{where}: bad guard ({str(exc).splitlines()[0]})") from exc


def _expect_any(e: Any, form: str, where: str) -> Expect:
    if form == "compact" or isinstance(e, str):
        if not isinstance(e, str):
            raise DslError(f"{where}: expect must be a clause string")
        return parse_expect(e)
    if not isinstance(e, dict):
        raise DslError(f"{where}: expect must be an object")
    kw = {k: v for k, v in e.items() if v is not None}
    if "target" in kw:
        kw["target"] = _target_obj(kw["target"], where)
    for k in ("item", "block"):
        if k in kw:
            kw[k] = norm_item(kw[k])
    if "dimension" in kw:
        kw["dimension"] = norm_dimension(kw["dimension"])
    if "fields" in kw:
        kw["fields"] = tuple(kw["fields"])
    try:
        return Expect(**kw).check()
    except DslError:
        raise
    except Exception as exc:
        raise DslError(f"{where}: bad expect ({str(exc).splitlines()[0]})") from exc


def parse_landmark(text: str) -> LandmarkProposal:
    kv: dict[str, str] = {}
    for tok in str(text).split():
        if "=" not in tok:
            raise DslError(f"landmark: {tok!r} is not key=value")
        k, v = tok.split("=", 1)
        kv[k] = v
    if set(kv) != {"name", "kind", "target"}:
        raise DslError("landmark needs exactly name=, kind=, target=")
    if not re.match(r"^[a-z0-9_]{1,40}$", kv["name"]) or not re.match(r"^[a-z0-9_]{1,24}$", kv["kind"]):
        raise DslError("landmark name / kind: lowercase words joined by _")
    return LandmarkProposal(name=kv["name"], kind=kv["kind"], target=parse_target(kv["target"]))


def parse_program(text: str | dict[str, Any], *, form: str = "compact", max_steps: int = 5, tree: bool = False) -> ParseResult:
    """Validate a model answer into a :class:`Program` (all errors collected). One coercion only,
    toward the safer reading: ``on_fail: skip`` on an op that is not optional becomes ``replan``
    (a warning, not an error). In the SimBody run with the real Commander (2026-10-07) that one
    slip sent 3 of 5 programs to a repair round, a whole extra Sonnet call each.

    ``tree`` (flag ``commander.objective_tree``): the answer may carry ``tree`` edit ops (shape-checked here,
    a bad op is dropped with a warning) and ``serves`` may name a dotted tree node id. Off: unchanged."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        obj = text if isinstance(text, dict) else load_json(text)
    except DslError as exc:
        return ParseResult(None, [str(exc)], form, text)
    if not isinstance(obj, dict):
        return ParseResult(None, ["the answer must be a JSON object"], form, obj)
    allowed = {"intent", "confidence", "escalate", "strategy_change", "strategy", "landmarks", "replan_if", "steps"}
    if tree:
        allowed.add("tree")
    extra = set(obj) - allowed
    if extra:
        errors.append(f"unknown top-level fields: {', '.join(sorted(extra))}")
    intent = _req(obj, "intent", (str,), "program", errors)
    conf = _req(obj, "confidence", (int, float), "program", errors)
    esc = _req(obj, "escalate", (bool,), "program", errors)
    sc = obj.get("strategy_change", False)
    if not isinstance(sc, bool):
        errors.append("program.strategy_change: expected bool")
        sc = False
    if intent is not None and len(intent) > 240:
        errors.append("program.intent: at most 200 characters")
    if conf is not None and not 0.0 <= float(conf) <= 1.0:
        errors.append("program.confidence: must be in [0, 1]")
    strategy: Strategy | None = None
    st = obj.get("strategy")
    if st is not None:
        if not isinstance(st, dict) or not isinstance(st.get("route"), str):
            errors.append("program.strategy: {route, subgoals, reason} or null")
        else:
            subs: list[tuple[str, float | None]] = []
            for s in st.get("subgoals") or []:
                m = re.match(r"^([a-z0-9_]{1,40})(?::(\d+(?:\.\d+)?))?$", str(s).strip())
                if not m:
                    errors.append(f"strategy.subgoals: bad entry {s!r} (name or name:deadline_s)")
                    continue
                subs.append((m.group(1), float(m.group(2)) if m.group(2) else None))
            if len(subs) > 3:
                errors.append("strategy.subgoals: at most 3")
            strategy = Strategy(route=st["route"][:40], subgoals=tuple(subs[:3]), reason=str(st.get("reason") or "")[:160])
    landmarks: list[LandmarkProposal] = []
    for i, lm in enumerate(obj.get("landmarks") or []):
        try:
            if isinstance(lm, str):
                landmarks.append(parse_landmark(lm))
            elif isinstance(lm, dict):
                landmarks.append(LandmarkProposal(name=str(lm.get("name")), kind=str(lm.get("kind")), target=_target_obj(lm.get("target"), f"landmarks[{i}]")))
            else:
                errors.append(f"landmarks[{i}]: bad entry")
        except DslError as exc:
            errors.append(f"landmarks[{i}]: {exc}")
    if len(landmarks) > 3:
        errors.append("landmarks: at most 3")
    replan_if: list[Guard] = []
    for i, g in enumerate(obj.get("replan_if") or []):
        try:
            replan_if.append(_guard_any(g, form, f"replan_if[{i}]"))
        except DslError as exc:
            # a program-level replan condition only adds replans: drop a bad one instead of a repair round
            # (live S1 2026-10-07: Opus wrote 'landmark_recorded' and free text there; 2 of 5 plans paid a repair call)
            warnings.append(f"replan_if[{i}] dropped: {exc}"[:200])
    if len(replan_if) > 3:
        warnings.append(f"replan_if: kept the first 3 of {len(replan_if)}")
        replan_if = replan_if[:3]
    steps_raw = obj.get("steps")
    steps: list[Step] = []
    if not isinstance(steps_raw, list) or not steps_raw:
        errors.append("program.steps: 1 to 5 steps")
        steps_raw = []
    if len(steps_raw) > max_steps:
        errors.append(f"program.steps: at most {max_steps} steps")
    for i, s in enumerate(steps_raw[:max_steps]):
        where = f"steps[{i}]"
        if not isinstance(s, dict):
            errors.append(f"{where}: must be an object")
            continue
        op = s.get("op")
        if op not in OPS:
            errors.append(f"{where}.op: unknown op {op!r}")
            continue
        spec = OPS[op]
        try:
            if form == "typed" and "args_json" in s:
                aj = s.get("args_json")
                args_obj = load_json(aj) if isinstance(aj, str) and aj.strip() else {}
                if not isinstance(args_obj, dict):
                    raise DslError("args_json must encode an object")
                args = parse_args(op, args_obj)
            else:
                a = s.get("args", "")
                if a is not None and not isinstance(a, (str, dict)):
                    raise DslError("args must be a clause string")
                args = parse_args(op, a or "")
        except DslError as exc:
            errors.append(f"{where}: {exc}")
            continue
        budget = s.get("budget_s")
        if not _finite(budget) or budget <= 0:
            errors.append(f"{where}.budget_s: a positive number of IGT seconds")
            continue
        if budget > spec.budget[1]:
            errors.append(f"{where}.budget_s: {budget} exceeds the {op} maximum {spec.budget[1]:g}")
            continue
        guards: list[Guard] = []
        for j, g in enumerate(s.get("guards") or []):
            try:
                guards.append(_guard_any(g, form, f"{where}.guards[{j}]"))
            except DslError as exc:
                errors.append(f"{where}.guards[{j}]: {exc}")
        if len(guards) > 4:
            errors.append(f"{where}.guards: at most 4")
        expects: list[Expect] = []
        for j, e in enumerate(s.get("expect") or []):
            try:
                expects.append(_expect_any(e, form, f"{where}.expect[{j}]"))
            except DslError as exc:
                errors.append(f"{where}.expect[{j}]: {exc}")
        if len(expects) > 3:
            errors.append(f"{where}.expect: at most 3")
        on_fail = s.get("on_fail", "replan")
        if on_fail not in ("replan", "skip", "stop"):
            errors.append(f"{where}.on_fail: replan, skip or stop")
            on_fail = "replan"
        if on_fail == "skip" and not spec.optional:
            warnings.append(f"{where}.on_fail: skip on {spec.name} (not optional) read as replan")
            on_fail = "replan"
        why = s.get("why") or ""
        if not isinstance(why, str):
            errors.append(f"{where}.why: a string")
            why = ""
        serves = s.get("serves")
        if serves is not None and (not isinstance(serves, str) or not re.match(r"^[a-z0-9_.]{1,60}$" if tree else r"^[a-z0-9_]{1,40}$", serves)):
            errors.append(f"{where}.serves: a sub-goal name or null")
            serves = None
        steps.append(Step(op=op, args=args, why=why[:160], budget_s=float(budget), guards=tuple(guards), expect=tuple(expects), on_fail=on_fail, serves=serves))
    tree_ops: tuple[TreeOp, ...] = ()
    if tree:
        from .tree_ops import parse_tree_ops

        tree_ops, tw = parse_tree_ops(obj.get("tree"))
        warnings += tw
    if errors:
        return ParseResult(None, errors, form, obj, warnings)
    prog = Program(
        intent=str(intent)[:240],
        confidence=float(conf),
        escalate=bool(esc),
        strategy_change=bool(sc),
        strategy=strategy,
        landmarks=tuple(landmarks),
        replan_if=tuple(replan_if),
        steps=tuple(steps),
        tree=tree_ops,
    )
    return ParseResult(prog, [], form, obj, warnings)


# --- wire schemas -------------------------------------------------------------------------------------------------


def _strategy_schema() -> dict[str, Any]:
    return {
        "anyOf": [
            {"type": "null"},
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["route", "subgoals", "reason"],
                "properties": {
                    "route": {"type": "string", "description": "route of record, e.g. structureless | village | shipwreck | ruined_portal | bastion:<type> | fortress_first"},
                    "subgoals": {"type": "array", "items": {"type": "string"}, "description": "<= 3 entries name or name:deadline_igt_s"},
                    "reason": {"type": "string", "description": "<= 160 chars"},
                },
            },
        ],
        "description": "only an escalation (Opus) call may set this; null otherwise",
    }


def program_wire_schema(form: str = "compact", ops: Sequence[str] | None = None, *, tree: bool = False) -> dict[str, Any]:
    """The provider-safe JSON schema of a program answer (bounds in descriptions; code validates). ``tree``
    (flag ``commander.objective_tree``) adds the ``tree`` edit-op field; off, the schema is unchanged."""
    if tree:
        from .tree_ops import tree_property

        out = program_wire_schema(form, ops)
        out["required"] = [*out["required"], "tree"]
        out["properties"] = {**out["properties"], "tree": tree_property()}
        return out
    names = list(ops or OP_NAMES)
    if form == "compact":
        step = {
            "type": "object",
            "additionalProperties": False,
            "required": ["op", "args", "why", "budget_s", "guards", "expect", "on_fail", "serves"],
            "properties": {
                "op": {"type": "string", "enum": names},
                "args": {"type": "string", "description": "key=value clauses, e.g. 'target=spot:t0 stop_within=3 expect_block=#logs'"},
                "why": {"type": "string", "description": "<= 120 chars"},
                "budget_s": {"type": "number", "description": "IGT seconds, 1..op max"},
                "guards": {"type": "array", "items": {"type": "string"}, "description": "<= 4 guard clauses, e.g. 'no_progress(6s,2b)'"},
                "expect": {"type": "array", "items": {"type": "string"}, "description": "<= 3 expect clauses, e.g. 'has_item(#logs,4)'"},
                "on_fail": {"type": "string", "enum": ["replan", "skip", "stop"]},
                "serves": {"type": ["string", "null"], "description": "the strategy sub-goal this step serves"},
            },
        }
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["intent", "confidence", "escalate", "strategy_change", "strategy", "landmarks", "replan_if", "steps"],
            "properties": {
                "intent": {"type": "string", "description": "<= 200 chars: what this program achieves and why now"},
                "confidence": {"type": "number", "description": "0..1: your probability that every step verifies"},
                "escalate": {"type": "boolean", "description": "true if this needs the stronger model"},
                "strategy_change": {"type": "boolean"},
                "strategy": _strategy_schema(),
                "landmarks": {"type": "array", "items": {"type": "string"}, "description": "<= 3: 'name=<w> kind=<w> target=<target>'"},
                "replan_if": {"type": "array", "items": {"type": "string"}, "description": "<= 3 guard clauses"},
                "steps": {"type": "array", "items": step, "description": "1..5 steps"},
            },
        }
    num_or_null = {"type": ["number", "null"]}
    target = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "landmark", "xyz", "spot", "mark", "cell", "pixel", "image", "bearing_deg", "distance"],
        "properties": {
            "kind": {"type": "string", "enum": ["landmark", "xyz", "spot", "mark", "cell", "pixel", "bearing"]},
            "landmark": {"type": ["string", "null"]},
            "xyz": {"type": ["array", "null"], "items": {"type": "number"}},
            "spot": {"type": ["string", "null"]},
            "mark": {"type": ["string", "null"]},
            "cell": {"type": ["string", "null"]},
            "pixel": {"type": ["array", "null"], "items": {"type": "number"}},
            "image": {"type": ["integer", "null"]},
            "bearing_deg": num_or_null,
            "distance": num_or_null,
        },
    }
    guard = {
        "type": "object",
        "additionalProperties": False,
        "required": ["guard", "effect", "hp", "n", "cls", "blocks", "seconds", "y", "item", "center"],
        "properties": {
            "guard": {"type": "string", "enum": list(GUARD_ARGS)},
            "effect": {"type": "string", "enum": ["fail", "done"]},
            "hp": num_or_null, "n": {"type": ["integer", "null"]}, "cls": {"type": ["string", "null"]},
            "blocks": num_or_null, "seconds": num_or_null, "y": num_or_null, "item": {"type": ["string", "null"]},
            "center": {"anyOf": [target, {"type": "null"}]},
        },
    }
    expect = {
        "type": "object",
        "additionalProperties": False,
        "required": ["expect", "item", "n", "target", "blocks", "dimension", "block", "milestone", "lo", "hi", "kind", "fields"],
        "properties": {
            "expect": {"type": "string", "enum": list(EXPECT_ARGS)},
            "item": {"type": ["string", "null"]}, "n": {"type": ["integer", "null"]},
            "target": {"anyOf": [target, {"type": "null"}]}, "blocks": num_or_null,
            "dimension": {"type": ["string", "null"]}, "block": {"type": ["string", "null"]}, "milestone": {"type": ["string", "null"]},
            "lo": num_or_null, "hi": num_or_null, "kind": {"type": ["string", "null"]},
            "fields": {"type": ["array", "null"], "items": {"type": "string"}},
        },
    }
    step = {
        "type": "object",
        "additionalProperties": False,
        "required": ["op", "args_json", "why", "budget_s", "guards", "expect", "on_fail", "serves"],
        "properties": {
            "op": {"type": "string", "enum": names},
            "args_json": {"type": "string", "description": "the op's arguments as a JSON object; targets as clause strings (spot:t0, L3, xyz:X/Y/Z)"},
            "why": {"type": "string"},
            "budget_s": {"type": "number"},
            "guards": {"type": "array", "items": guard},
            "expect": {"type": "array", "items": expect},
            "on_fail": {"type": "string", "enum": ["replan", "skip", "stop"]},
            "serves": {"type": ["string", "null"]},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["intent", "confidence", "escalate", "strategy_change", "strategy", "landmarks", "replan_if", "steps"],
        "properties": {
            "intent": {"type": "string"},
            "confidence": {"type": "number"},
            "escalate": {"type": "boolean"},
            "strategy_change": {"type": "boolean"},
            "strategy": _strategy_schema(),
            "landmarks": {"type": "array", "items": {"type": "string"}},
            "replan_if": {"type": "array", "items": guard},
            "steps": {"type": "array", "items": step},
        },
    }


GLANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["seen", "verdict", "reason", "hazard", "adjust_param", "adjust_value"],
    "properties": {
        # [eval 2026-10-07] first, so the model looks before it judges and has a place for the
        # description it otherwise wrote as prose (Haiku: ~700 output tokens of text, 8-11 s,
        # and an underwater frame called "safe, no hazards")
        "seen": {"type": "string", "description": "<= 80 chars: what the frame shows (underwater? cave? lava? an edge? the target?)"},
        "verdict": {"type": "string", "enum": ["continue", "abort", "adjust", "escalate"]},
        "reason": {"type": "string", "description": "<= 120 chars"},
        "hazard": {"type": "string", "enum": ["none", "lava", "drop", "water", "mob", "stuck", "wrong_target", "other"]},
        "adjust_param": {"type": ["string", "null"], "description": "target_offset_yaw | target_offset_blocks | count | budget_extend (adjust only)"},
        "adjust_value": {"type": ["number", "null"]},
    },
}

CRITIC_PRECONDITIONS = ("eat_first", "set_respawn_first", "bank_first", "gold_boots_first", "shelter_first", "wait_for_day", "more_blocks_first")
CRITIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "risk", "reason", "precondition"],
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "veto", "approve_with_precondition"]},
        "risk": {"type": "string", "enum": ["low", "medium", "high"]},
        "reason": {"type": "string", "description": "<= 160 chars"},
        "precondition": {"type": ["string", "null"], "enum": [*CRITIC_PRECONDITIONS, None]},
    },
}


__all__ = [
    "DEFAULT_MIN_CONFIDENCE",
    "unavailable_ops",
    "CRITIC_PRECONDITIONS",
    "CRITIC_SCHEMA",
    "DIMENSIONS",
    "EXPECT_ARGS",
    "GLANCE_SCHEMA",
    "GUARD_ARGS",
    "GUARDS_ALL",
    "GUARDS_GUI",
    "GUARDS_STATIONARY",
    "ITEM_GROUPS",
    "OPS",
    "OP_NAMES",
    "SAFETY_OPS",
    "Arg",
    "DslError",
    "Expect",
    "Guard",
    "LandmarkProposal",
    "OpSpec",
    "ParseResult",
    "Program",
    "Step",
    "Strategy",
    "TargetRef",
    "format_args",
    "item_members",
    "load_json",
    "norm_dimension",
    "norm_item",
    "parse_args",
    "parse_expect",
    "parse_guard",
    "parse_landmark",
    "parse_program",
    "parse_target",
    "program_wire_schema",
]
