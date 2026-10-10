"""StepCompiler: a validated :class:`~rsg.commander.dsl.Step` -> a :class:`StepPlan` of skill calls.

Per step: one or more :class:`PlannedCall` (skill, validated params, IGT budget), the final
guards (op-accepted kinds only; defaults the model may only tighten, within 2x, [R8]),
the expectations (the op's defaults when the model gave none), the risk class (critic or
not, Sonnet or Opus) and the failure-key target cell ([R2]).

Compile time also runs the **feasibility pass** ([R2]) on step 1 (later steps against the
state that earlier steps' expectations promise): tool requirements against the verified
ledger, the skill's preconditions, a dry run of the gates, and the failure index (a key
with 2+ failures and an unchanged state fingerprint is infeasible). Every problem is a
validator error string that goes to the repair round.

Targets resolve to positions from F3 and the ledgers only: landmarks, xyz, spotter targets,
set-of-marks / grid cells (bearing from the frame geometry recorded with the packet), and
bearings. A model's distance estimate only sets a walking leg's length, never a block cell.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

from rsg.core.version import TICKS_PER_SECOND

from .dsl import OPS, DslError, Expect, Guard, OpSpec, Step, TargetRef, format_args, item_members, parse_guard
from .memory import BUDGET_CLASSES, MOVED_B, REPLAN_SKILLS, CommanderMemory, FailureKey, budget_retry_left, escalated_budget, fingerprint, moved_retry_left

MOTOR_LIKE = ("motor.", "reflex.")
DEFAULT_LEG_BLOCKS = 8.0
DUSK_TICK = 12000

PILLAR_BLOCKS = ("minecraft:cobblestone", "minecraft:netherrack", "minecraft:dirt", "minecraft:oak_planks", "minecraft:blackstone")

TOOL_NEEDS: dict[str, tuple[str, str]] = {
    "mine_down": ("#pickaxes", "a pickaxe"),
    "tunnel": ("#pickaxes", "a pickaxe"),
    "dig_to_stronghold": ("#pickaxes", "a pickaxe"),
    "light_portal": ("minecraft:flint_and_steel", "flint and steel"),
}
"""op -> (item / group, what) that must be held (verified) before the op can run."""


@dataclass(frozen=True)
class FrameGeometry:
    """How the frame in the packet maps to angles ([R7] marks and cells)."""

    width: int
    height: int
    yaw: float
    pitch: float
    hfov_deg: float
    marks: Mapping[str, tuple[float, float, float | None]] = field(default_factory=dict)  # mark -> (u, v, distance est)

    def angles(self, u: float, v: float) -> tuple[float, float]:
        """Absolute (yaw, pitch) of image pixel (u, v) (pinhole camera, square pixels).

        The pixel's ray is rotated by the camera pitch before it is split into yaw and pitch: adding
        atan offsets to the facing independently is off by ~9 degrees of yaw a quarter frame from the
        centre when looking 45 degrees down (the usual mining / aiming pose)."""
        w, h = float(self.width), float(self.height)
        fx = (w / 2.0) / math.tan(math.radians(self.hfov_deg) / 2.0)
        a = (u - w / 2.0) / fx  # right, in units of the focal length
        b = (v - h / 2.0) / fx  # down
        th = math.radians(self.pitch)  # Minecraft pitch: positive looks down
        fwd = math.cos(th) - b * math.sin(th)  # the ray's level-forward component
        down = math.sin(th) + b * math.cos(th)
        dyaw = math.degrees(math.atan2(a, fwd))
        pitch = math.degrees(math.atan2(down, math.hypot(a, fwd)))
        yaw = ((self.yaw + dyaw + 180.0) % 360.0) - 180.0
        return yaw, max(-90.0, min(90.0, pitch))

    def cell_center(self, cell: str) -> tuple[float, float]:
        col = ord(cell[0]) - ord("a")  # a..h (8 columns)
        row = int(cell[1]) - 1  # 1..4 (4 rows)
        return (col + 0.5) * self.width / 8.0, (row + 0.5) * self.height / 4.0


@dataclass(frozen=True)
class Resolved:
    x: float
    z: float
    y: float | None
    yaw: float | None
    pitch: float | None
    source: str
    cell: str  # failure-key target cell

    @property
    def xz(self) -> tuple[float, float]:
        return self.x, self.z


@dataclass
class PlannedCall:
    skill: str
    params: dict[str, Any]
    label: str = ""


@dataclass
class StepPlan:
    uid: str
    step: Step
    calls: list[PlannedCall]
    guards: tuple[Guard, ...]
    expects: tuple[Expect, ...]
    budget_ticks: int
    risky: bool
    critic_model: str | None  # "sonnet" | "opus" | None
    target: Resolved | None
    cell: str
    stationary: bool
    notes: list[str] = field(default_factory=list)

    def failure_key(self, reason_cls: str) -> FailureKey:
        skill = self.calls[0].skill if self.calls else self.step.op
        return (skill, reason_cls, self.cell)

    def describe(self) -> str:
        calls = " + ".join(f"{c.skill} {_compact(c.params)}".strip() for c in self.calls)
        return f"{self.step.short()} -> {calls}"


def _compact(params: Mapping[str, Any], limit: int = 120) -> str:
    import json

    t = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return t if len(t) <= limit else t[: limit - 3] + "..."


def _dir(yaw: float) -> tuple[float, float]:
    """F3 yaw: 0 = south (+Z), 90 = west (-X)."""
    r = math.radians(yaw)
    return -math.sin(r), math.cos(r)


def cardinal(yaw: float) -> str:
    """F3 yaw -> the primitive's cardinal heading (0 south, 90 west, 180 north, -90 east)."""
    y = (float(yaw) + 360.0) % 360.0
    return ("south", "west", "north", "east")[int(((y + 45.0) % 360.0) // 90.0)]


def cell_key(x: float, z: float) -> str:
    return f"{math.floor(x / 16)},{math.floor(z / 16)}"


def _view_pos(view: Any) -> tuple[float, float, float] | None:
    try:
        p = view.position.value_or_none()
    except Exception:  # noqa: BLE001
        return None
    return None if p is None else (p.x, p.y, p.z)


def _view_dim(view: Any) -> str | None:
    try:
        d = view.dimension.value_or_none()
    except Exception:  # noqa: BLE001
        return None
    return None if d is None else getattr(d, "value", str(d))


def inv_count(view: Any, item: str) -> int | None:
    try:
        inv = view.inventory
        if not inv.known:
            return None
        return sum(inv.count(m) or 0 for m in item_members(item))
    except Exception:  # noqa: BLE001
        return None


PROGRESS_STOP_OPS = frozenset({"gather", "mine_down"})
"""Ops whose skills stop on progress with ``commander.progress_stop``: their count guard is only a hang net."""


def progress_default_guards(spec: OpSpec, progress_stop: bool, hang_net_s: float = 60.0) -> tuple[str, ...]:
    """The op's default guards; with ``progress_stop`` gather / mine_down keep ``no_progress(<hang_net_s>s,1b)`` (with
    the monitor's exemptions) instead of the 20 s count window that cut slow harvests (DEBT.md:112)."""
    if not progress_stop or spec.name not in PROGRESS_STOP_OPS:
        return spec.default_guards
    return tuple(f"no_progress({hang_net_s:g}s,1b)" if g.startswith("no_progress(") else g for g in spec.default_guards)


class StepCompiler:
    """Compiles steps against the real registry, the memory, and the current view."""

    def __init__(
        self,
        registry: Any,
        memory: CommanderMemory,
        *,
        predicates: Any = None,
        gates: Any = None,
        retreat_hp: Callable[[], float] | None = None,
        directive: Callable[[], Any] | None = None,
    ) -> None:
        self.registry = registry
        self.memory = memory
        self.predicates = predicates
        self.gates = gates
        self._retreat_hp = retreat_hp or (lambda: 10.0)
        self._directive = directive or (lambda: None)
        self.allow_reflex = False  # advisory control (docs/ADVISORY_CONTROL.md): use_skill may run reflex.* (the model's option)
        # R3 progress-based stopping (flag commander.progress_stop, docs/STUDY_EARLY_GAME.md section 5): gather and
        # mine_down stop on progress inside the skill; their 20 s count guard becomes a hang net of hang_net_s
        self.progress_stop = False
        self.hang_net_s = 60.0

    # -- targets -------------------------------------------------------------------------------------------
    def resolve(self, t: TargetRef, view: Any, geom: FrameGeometry | None) -> Resolved:
        here = _view_pos(view)
        if t.kind == "landmark":
            lm = self.memory.landmark(t.landmark or "")
            if lm is None:
                raise DslError(f"unknown landmark {t.landmark} (MEMORY lists the known ones)")
            return Resolved(lm.x, lm.z, lm.y, None, None, f"landmark {lm.lid}", lm.lid)
        if t.kind == "xyz":
            x, y, z = t.xyz  # type: ignore[misc]
            return Resolved(x, z, y, None, None, "xyz", cell_key(x, z))
        yaw: float | None = None
        pitch: float | None = None
        dist: float | None = t.distance
        if t.kind == "spot":
            sp = self.memory.spots.get(t.spot or "")
            if sp is None or sp.yaw is None:
                raise DslError(f"unknown spot target {t.spot} (SURROUNDINGS lists t0..)")
            yaw, pitch = sp.yaw, sp.pitch
            dist = dist or sp.distance
        elif t.kind == "bearing":
            yaw = t.bearing_deg
        elif t.kind in ("mark", "cell", "pixel"):
            if geom is None:
                raise DslError(f"{t.kind} target needs the current frame (none was sent)")
            if t.kind == "mark":
                m = geom.marks.get(t.mark or "")
                if m is None:
                    raise DslError(f"mark {t.mark} is not on the frame (marks: {', '.join(sorted(geom.marks)) or 'none'})")
                yaw, pitch = geom.angles(m[0], m[1])
                dist = dist or m[2]
            elif t.kind == "cell":
                yaw, pitch = geom.angles(*geom.cell_center(t.cell or "a1"))
            else:
                u, v = t.pixel  # type: ignore[misc]
                if t.image not in (None, 0) or not (0 <= u < geom.width and 0 <= v < geom.height):
                    raise DslError(f"pixel {t.pixel} is off image 0 ({geom.width}x{geom.height})")
                yaw, pitch = geom.angles(u, v)
        if yaw is None:
            raise DslError(f"cannot resolve {t.kind} target")
        if here is None:
            raise DslError("a bearing target needs the F3 position (unknown now: reread first)")
        d = min(max(dist or DEFAULT_LEG_BLOCKS, 1.0), 64.0)
        dx, dz = _dir(yaw)
        x, z = here[0] + dx * d, here[2] + dz * d
        return Resolved(x, z, None, yaw, pitch, f"{t.kind} bearing {yaw:.0f} ~{d:.0f}b", cell_key(x, z))

    # -- guards ----------------------------------------------------------------------------------------------
    def final_guards(self, spec: OpSpec, step: Step, errors: list[str]) -> tuple[Guard, ...]:
        """Op-accepted kinds only; defaults the model may only tighten (within 2x) ([R8])."""
        out: list[Guard] = []
        defaults = {g.guard: g for g in (parse_guard(c) for c in progress_default_guards(spec, self.progress_stop, self.hang_net_s))}
        given: dict[str, Guard] = {}
        for g in step.guards:
            if g.guard not in spec.guards:
                errors.append(f"guard {g.guard} is not accepted by {spec.name} (accepted: {', '.join(sorted(spec.guards))})")
                continue
            given[g.guard] = g
        for kind, d in defaults.items():
            g = given.pop(kind, None)
            if g is None:
                out.append(d)
                continue
            if kind == "no_progress":
                secs = min(d.seconds or 8.0, max(g.seconds or 8.0, (d.seconds or 8.0) / 2.0))
                blocks = max(d.blocks or 1.0, min(g.blocks or 1.0, (d.blocks or 1.0) * 2.0))
                out.append(d.model_copy(update={"seconds": secs, "blocks": blocks}))
            else:
                out.append(g)
        floor = float(self._retreat_hp())
        for g in given.values():
            if g.guard == "health_below" and (g.hp or 0) < floor:
                g = g.model_copy(update={"hp": floor})
            if g.guard == "no_progress":
                g = g.model_copy(update={"seconds": max(g.seconds or 4.0, 4.0)})
            out.append(g)
        return tuple(out)

    # -- expectations ----------------------------------------------------------------------------------------
    def default_expects(self, step: Step, view: Any, target: Resolved | None) -> tuple[Expect, ...]:
        a, op = step.args, step.op
        E = Expect
        if op in ("goto",) and target is not None:
            return (E(expect="near", target=TargetRef(kind="xyz", xyz=(target.x, target.y or 64.0, target.z)), blocks=float(a.get("tol", 2.0)) + 1.0),)
        if op in ("walk_bearing", "tunnel", "approach") and target is not None:
            out = [E(expect="near", target=TargetRef(kind="xyz", xyz=(target.x, target.y or 64.0, target.z)), blocks=float(a.get("stop_within", 2.0)) + 1.0)]
            if op == "approach" and a.get("expect_block"):
                out.append(E(expect="targeting", block=a["expect_block"]))
            return tuple(out)
        if op == "gather":
            return (E(expect="has_item", item=a["item"], n=int(a["count"])),)  # count = the total to hold
        if op == "mine_down":
            return (E(expect="y_between", lo=float(a["target_y_min"]) - 1, hi=float(a["target_y_max"]) + 1),)
        if op == "craft":
            return tuple(E(expect="has_item", item=i, n=n) for i, n in a["items"][:3])
        if op == "smelt":
            return (E(expect="has_item", item=a["item"], n=int(a["n"])),)
        if op == "place":
            return (E(expect="targeting", block=a["block"]),)
        if op == "bucket":
            want = {"fill": f"minecraft:{a['fluid']}_bucket", "scoop": f"minecraft:{a['fluid']}_bucket", "pour": "minecraft:bucket"}[a["action"]]
            return (E(expect="has_item", item=want, n=1),)
        if op == "golem":
            return (E(expect="has_item", item="minecraft:iron_ingot", n=3),)
        if op == "find_lava":
            # portal.find_lava records a surface pool as lava_pool and cave lava as cave_lava
            return (E(expect="landmark_recorded", kind="cave_lava" if a.get("cave") else "lava_pool"),)
        if op == "build_portal":
            return (E(expect="milestone", milestone="portal.frame_cast"),)
        if op == "light_portal":
            return (E(expect="milestone", milestone="portal.lit"),)
        if op == "enter_portal":
            here = _view_dim(view)
            other = "minecraft:the_nether" if here in (None, "minecraft:overworld") else "minecraft:overworld"
            return (E(expect="dimension", dimension=other),)
        if op == "find_structure":
            want = a.get("want", "any")
            return () if want == "any" else (E(expect="landmark_recorded", kind=want),)
        if op == "gold_boots":
            return (E(expect="milestone", milestone="nether.gold_boots_on"),)
        if op in ("barter", "pearls_endermen"):
            return (E(expect="has_item", item="minecraft:ender_pearl", n=int(a["target_pearls"])),)
        if op == "blaze_rods":
            return (E(expect="has_item", item="minecraft:blaze_rod", n=int(a["target_rods"])),)
        if op == "exit_nether":
            return (E(expect="dimension", dimension="minecraft:overworld"),)
        if op == "craft_eyes":
            return (E(expect="has_item", item="minecraft:ender_eye", n=int(a["target"])),)
        if op == "end_arrival":
            return (E(expect="milestone", milestone="end.inside_ring"),)
        if op == "crystals":
            return (E(expect="milestone", milestone="dragon.crystals_cleared"),)
        if op == "dragon":
            return (E(expect="milestone", milestone="dragon.killed"),)
        if op == "pillar":
            pos = _view_pos(view)
            if pos is not None:
                y = math.floor(pos[1]) + int(a["n"])
                return (E(expect="y_between", lo=float(y - 1), hi=float(y + 1)),)
        if op == "reread":
            return (E(expect="fields_ok", fields=tuple(a.get("fields") or ("inventory",))),)
        return ()

    # -- the mapping op -> skill calls ------------------------------------------------------------------------
    def calls_for(self, step: Step, view: Any, target: Resolved | None) -> list[PlannedCall]:
        a, op = step.args, step.op
        dim = _view_dim(view)
        nether = dim == "minecraft:the_nether"
        C = PlannedCall
        if op == "goto":
            assert target is not None
            if nether:
                return [C("nether.travel", {"x": target.x, "z": target.z, "stop_blocks": float(a.get("tol", 2.0))})]
            # the DSL allows tol up to 16 (it also sizes the near() check); walk_to stops within 3 at most
            return [C("overworld.walk_to", {"x": target.x, "z": target.z, "tol": _walk_tol(a.get("tol", 2.0))})]
        if op == "walk_bearing":
            assert target is not None
            return [C("overworld.walk_to", {"x": target.x, "z": target.z, "tol": 2.0})]
        if op == "approach":
            assert target is not None
            here = _view_pos(view)
            stop = float(a.get("stop_within", 3.0))
            x, z = target.x, target.z
            if here is not None:
                dx, dz = x - here[0], z - here[2]
                d = math.hypot(dx, dz)
                if d > stop and d > 0:
                    k = (d - stop + 0.5) / d
                    x, z = here[0] + dx * k, here[2] + dz * k
            out = [C("overworld.walk_to", {"x": x, "z": z, "tol": _walk_tol(max(1.0, stop / 2.0))})]
            look: dict[str, Any] = {"x": target.x, "z": target.z}
            if target.y is not None:
                look["y"] = target.y
            if target.yaw is not None:
                look["yaw"] = target.yaw
            if a.get("expect_block"):
                look["expect_block"] = a["expect_block"]
            out.append(C("commander.look_verify", look))
            return out
        if op == "look_around":
            return [C("commander.survey", {"views": int(a.get("views", 4)), "pitch": float(a.get("pitch", 10.0))})]
        if op == "spawn_survey":
            return [C("overworld.spawn_survey", {})]
        if op == "gather":
            # DSL count = the total to hold (idempotent on reissue); the skill's count = how many more
            have = inv_count(view, a["item"]) or 0
            item = a["item"] if not a["item"].startswith("#") else _group_gather_item(a["item"], view)
            return [C("overworld.gather", {"item": item, "count": max(1, min(64, int(a["count"]) - have))})]
        if op == "mine_down":
            p = {"target_y_min": int(a["target_y_min"]), "target_y_max": int(a["target_y_max"]), "mine_ores": bool(a.get("mine_ores", False))}
            if a.get("heading") is not None:
                p["heading"] = cardinal(a["heading"])
            return [C("overworld.staircase_down", p)]
        if op == "tunnel":
            skill = "commander.tunnel_1x2" if not nether else "commander.tunnel"
            return [C(skill, {"heading": cardinal(a["heading"]), "n": int(a["n"])})]
        if op == "craft":
            return [C("overworld.craft_kit", {"items": {i: n for i, n in a["items"]}, "gather": bool(a.get("gather", False))})]
        if op == "smelt":
            return [C("overworld.craft_kit", {"items": {a["item"]: int(a["n"])}})]
        if op == "place":
            assert target is not None
            p = {"x": math.floor(target.x), "y": math.floor(target.y if target.y is not None else 0), "z": math.floor(target.z), "item": a["block"]}
            p["face"] = a.get("face") or "up"  # the support face the block goes against (default: on top of the cell below)
            return [C("commander.place", p)]
        if op == "bucket":
            hold = {"fill": "minecraft:bucket", "scoop": "minecraft:bucket", "pour": f"minecraft:{a['fluid']}_bucket"}[a["action"]]
            return [C("commander.select", {"item": hold}), C("commander.use", {})]
        if op == "eat":
            return [C("survival.eat", {"target_hunger": a["target_hunger"]} if a.get("target_hunger") else {})]
        if op == "loot":
            m = {"village": "overworld.loot_village", "shipwreck": "overworld.loot_shipwreck", "ruined_portal": "overworld.ruined_portal_look", "buried_treasure": "overworld.buried_treasure"}
            return [C(m[a["structure"]], {})]
        if op == "golem":
            return [C("overworld.golem_pillar", {}), C("overworld.kill_golem", {})]
        if op == "find_lava":
            return [C("portal.find_lava", {"cave": bool(a.get("cave", False))})]
        if op == "build_portal":
            return [C("portal.prepare_pool", {}), C("portal.cast", {})]
        if op == "light_portal":
            return [C("portal.light", {})]
        if op == "set_base":
            return [C("portal.set_base", {"respawn": bool(a.get("respawn", True)), "spare_kit": bool(a.get("spare_kit", True))})]
        if op == "enter_portal":
            p: dict[str, Any] = {}
            if target is not None:
                p = {"x": target.x, "z": target.z}
            return [C("commander.enter_portal", p)]
        if op == "nether_arrival":
            return [C("nether.arrival", {})]
        if op == "find_structure":
            want = a.get("want", "any")
            return [C("nether.structure_search", {} if want == "any" else {"want": want})]
        if op == "classify_bastion":
            return [C("nether.bastion_classify", {})]
        if op == "gold_boots":
            return [C("nether.gold_boots", {})]
        if op == "bastion_gold":
            return [C("nether.reachable_gold" if a.get("route", "reachable") == "reachable" else "nether.bridge_chalice", {})]
        if op == "barter":
            return [C("nether.booth_barter", {"target_pearls": int(a["target_pearls"])})]
        if op == "pearls_endermen":
            if nether:
                return [C("nether.enderman_cell_hunt", {"target_pearls": int(a["target_pearls"])})]
            return [C("overworld.enderman_cell_hunt", {"pearls": int(a["target_pearls"])})]
        if op == "blaze_rods":
            return [C("nether.fortress_approach", {}), C("nether.spawner_bunker", {"target_rods": int(a["target_rods"])})]
        if op == "bank":
            return [C("nether.bank_at_portal" if nether else "survival.bank_objectives", {})]
        if op == "exit_nether":
            return [C("nether.exit_home_portal", {})]
        if op == "craft_eyes":
            return [C("endgame.craft_eyes", {"target": int(a["target"])})]
        if op == "triangulate":
            return [C("endgame.triangulate", {})]
        if op == "dig_to_stronghold":
            return [C("endgame.dig_to_stronghold", {"x": a["x"], "z": a["z"]})]
        if op == "stronghold_search":
            return [C("endgame.stronghold_dfs", {})]
        if op == "portal_room":
            return [C("endgame.portal_room", {"enter": bool(a.get("enter", True))})]
        if op == "end_arrival":
            return [C("endgame.end_arrival", {})]
        if op == "crystals":
            return [C("endgame.shoot_crystals", {})]
        if op == "dragon":
            return [C("endgame.first_perch_watch", {}), C("endgame.perch_bed" if a.get("mode") == "bed" else "endgame.perch_melee", {})]
        if op == "exit_end":
            return [C("endgame.exit_portal", {})]
        if op == "shelter":
            m = {"seal": "survival.seal_in", "sleep": "survival.sleep_or_seal_in", "seal_and_eat": "survival.seal_and_eat"}
            return [C(m[a.get("mode", "seal")], {})]
        if op == "retreat":
            return [C("survival.evade_threat", {})]
        if op == "fight":
            p = {"target_cls": a["target_cls"]}
            if a.get("bearing") is not None:
                p["bearing"] = a["bearing"]
            return [C("survival.fight_threat", p)]
        if op == "pillar":
            block = a.get("block") or next((b for b in PILLAR_BLOCKS if (inv_count(view, b) or 0) > 0), PILLAR_BLOCKS[0])
            return [C("commander.pillar", {"n": int(a["n"]), "item": block})]
        if op == "wait":
            p = {"seconds": float(a.get("seconds", 10.0))}
            if a.get("until"):
                p["until"] = a["until"]
            return [C("commander.wait", p)]
        if op == "reread":
            return [C("commander.reread", {"fields": list(a.get("fields") or ("inventory",))})]
        if op == "use_skill":
            skill = a["skill"]
            if skill.startswith(MOTOR_LIKE) and not (self.allow_reflex and skill.startswith("reflex.")):
                raise DslError(f"use_skill cannot run {skill}: motor.* / reflex.* are below the decision layer (RC-S11)")
            return [C(skill, dict(a.get("params") or {}))]
        raise DslError(f"op {op} has no compiler")

    # -- risk ------------------------------------------------------------------------------------------------
    def risk(self, step: Step, view: Any, firsts: Mapping[str, bool]) -> tuple[bool, str | None]:
        spec = OPS[step.op]
        r = spec.risky
        dim = _view_dim(view)
        risky, model = False, "sonnet"
        if r == "yes":
            risky = True
        elif r == "opus":
            risky, model = True, "opus"
        elif r == "nether":
            risky = dim == "minecraft:the_nether"
        elif r == "lava_bucket":
            risky = step.args.get("fluid") == "lava"
            model = "opus" if risky and step.args.get("action") == "pour" else "sonnet"
        elif r == "pillar":
            risky = int(step.args.get("n", 0)) > 4
        elif r == "dragon":
            risky = True
            model = "opus" if step.args.get("mode") == "bed" else "sonnet"
        elif r == "opus_first":
            risky = True
            other = "nether" if dim in (None, "minecraft:overworld") else "overworld"
            model = "opus" if not firsts.get(other, False) else "sonnet"
        return risky, (model if risky else None)

    # -- the step ---------------------------------------------------------------------------------------------
    def compile_step(self, step: Step, view: Any, *, geom: FrameGeometry | None = None, firsts: Mapping[str, bool] | None = None) -> tuple[StepPlan | None, list[str]]:
        errors: list[str] = []
        spec = OPS.get(step.op)
        if spec is None:
            return None, [f"unknown op {step.op}"]
        target: Resolved | None = None
        try:
            t = step.args.get("target")
            if isinstance(t, TargetRef):
                target = self.resolve(t, view, geom)
            elif step.op == "walk_bearing" or step.op == "tunnel":
                here = _view_pos(view)
                if here is None:
                    raise DslError(f"{step.op} needs the F3 position (unknown now: reread first)")
                yaw = float(step.args.get("yaw_deg", step.args.get("heading", 0.0)))
                d = float(step.args.get("blocks", step.args.get("n", 8)))
                dx, dz = _dir(yaw)
                x, z = here[0] + dx * d, here[2] + dz * d
                target = Resolved(x, z, None, yaw, 0.0, f"bearing {yaw:.0f} {d:.0f}b", cell_key(x, z))
            elif step.op == "dig_to_stronghold":
                target = Resolved(float(step.args["x"]), float(step.args["z"]), None, None, None, "xz", cell_key(step.args["x"], step.args["z"]))
            calls = self.calls_for(step, view, target)
        except DslError as exc:
            return None, [str(exc)]
        for c in calls:
            if c.skill not in self.registry:
                errors.append(f"{step.op} compiles to {c.skill}, which is not registered in this run")
                continue
            sk = self.registry.get(c.skill).spec
            try:
                c.params = sk.validate_params(dict(c.params))
            except Exception as exc:  # noqa: BLE001 - ValidationError / ValueError
                first = str(exc).splitlines()
                errors.append(f"{c.skill} params {format_args(step.op, step.args)!r} rejected: {' '.join(first[:3])[:200]}")
        guards = self.final_guards(spec, step, errors)
        expects = step.expect or self.default_expects(step, view, target)
        max_s = min(spec.budget[1], step.budget_s)
        budget_ticks = max(1, int(round(max_s * TICKS_PER_SECOND)))
        risky, model = self.risk(step, view, firsts or {})
        for c in calls if spec.risky != "pillar" else ():  # the op table's own rule decides for pillar (risky only above 4 blocks)
            if c.skill in self.registry:
                sk = self.registry.get(c.skill).spec
                if getattr(sk.risk, "value", "") == "high":
                    risky = True
                    model = model or "sonnet"
                if set(sk.gate_tags) & CRITIC_TAGS:
                    risky = True
                    model = model or "sonnet"
        cell = target.cell if target is not None else "-"
        if errors:
            return None, errors
        plan = StepPlan(
            uid=uuid.uuid4().hex[:10],
            step=step,
            calls=calls,
            guards=guards,
            expects=tuple(expects),
            budget_ticks=budget_ticks,
            risky=risky,
            critic_model=model if risky else None,
            target=target,
            cell=cell,
            stationary=spec.progress != "position",
        )
        if target is not None:
            plan.notes.append(f"target {target.source} -> ({target.x:.0f}, {target.z:.0f})")
        return plan, []

    # -- feasibility ([R2]) ------------------------------------------------------------------------------------
    def feasibility(self, plan: StepPlan, view: Any, *, promised: Iterable[str] = (), first: bool = True, trigger_changed: bool = False, trust_suspects: Iterable[str] = ()) -> list[str]:
        errs: list[str] = []
        op = plan.step.op
        need = TOOL_NEEDS.get(op)
        promised_set = set(promised)
        if op == "bucket":
            a = plan.step.args
            item = {"fill": "minecraft:bucket", "scoop": "minecraft:bucket", "pour": f"minecraft:{a['fluid']}_bucket"}[a["action"]]
            need = (item, item.removeprefix("minecraft:"))
        if need is not None:
            item, what = need
            have = inv_count(view, item)
            if have == 0 and not (promised_set & set(item_members(item)) or item in promised_set):
                errs.append(f"precondition: {plan.calls[0].skill if plan.calls else op} needs {what}; the verified ledger has none")
        if not first:
            return errs
        for c in plan.calls[:1]:
            if c.skill not in self.registry:
                continue
            sk = self.registry.get(c.skill).spec
            if self.predicates is not None:
                for pre in sk.preconditions:
                    try:
                        r = self.predicates.evaluate(pre, view)
                    except KeyError:
                        continue
                    if r.value is False:
                        errs.append(f"precondition: {c.skill} needs {pre.name} {dict(pre.args)}")
            if self.gates is not None:
                try:
                    ok, gate_ids = self.gates.allows(view, sk, self._directive())
                except Exception:  # noqa: BLE001 - a broken gate dry run never blocks compile; the live gates still run
                    ok, gate_ids = True, ()
                if not ok:
                    errs.append(f"gate: {c.skill} is blocked now by {', '.join(gate_ids) or 'a gate'}")
        if not trigger_changed:
            fp = fingerprint(view, trust_suspects)
            key = plan.failure_key("")
            p = _view_pos(view)
            hit = self.memory.blocked(key, fp, budget_ticks=plan.budget_ticks, pos=None if p is None else (p[0], p[2]))
            if hit is not None:
                k, e = hit
                if k[0] in REPLAN_SKILLS:
                    errs.append(_replan_check(plan, k, e))
                else:
                    errs.append(f"avoid: {key[0]} at {key[2]} failed {e.count}x ({e.last_reason}) and nothing relevant changed; choose a different step or target" + _budget_hint(plan, k, e))
        return errs


CRITIC_TAGS = frozenset(
    {"uses_bed", "enter_bastion", "approach_piglins", "break_gold_block", "melee", "attack_dragon", "leave_pillar_ring", "pearl_throw", "climb_pillar", "place_lava_frame_cell"}
)
"""Gate tags that send a step to the critic (docs/COMMANDER.md 9). ``lava_adjacent`` is on most
movement / mining skills, so it is left to the op's own risk flag (deviation: listing it here would
send every walk to the critic)."""


def _replan_check(plan: StepPlan, key: FailureKey, e: Any) -> str:
    """The CHECK text for a :data:`~rsg.commander.memory.REPLAN_SKILLS` step that failed from about here: it plans from
    what it reads where it starts, so the honest advice is what would make the next try differ, at the same target (live
    S2_portal 2026-10-09 111915: 'nothing relevant changed; choose a different step or target' after two build_portal
    no_site at the only known pool)."""
    op = REPLAN_SKILLS[key[0]][0]
    where = f"from within {MOVED_B:g} b of where the last try started" if e.pos is not None else "from here"
    if moved_retry_left(key, e):
        nxt = f"start it {MOVED_B:g}+ b away (another side of the pool) or after doing what its last reason names"
    else:
        nxt = "it failed from other places too: do what its last reason names before the next try, or change the approach at the same target"
    return f"avoid: {op} ({key[0]}) failed {e.count}x {where} ({e.last_reason}); {nxt}" + _budget_hint(plan, key, e)


def _budget_hint(plan: StepPlan, key: FailureKey, e: Any) -> str:
    """For a step that ran out of budget: the budget_s a retry needs to count as a different attempt (2026-10-08
    [early-fixes]); empty for other failure classes or when the budget was not recorded."""
    if key[1] not in BUDGET_CLASSES or not e.budget_ticks:
        return ""
    need_s = escalated_budget(e.budget_ticks) / TICKS_PER_SECOND
    spec = OPS.get(plan.step.op)
    cap_s = spec.budget[1] if spec is not None else None
    if cap_s is not None and need_s > cap_s:
        return f" (it already had {e.budget_ticks / TICKS_PER_SECOND:g}s; {plan.step.op}'s maximum is {cap_s:g}s)"
    if not budget_retry_left(key, e):  # one escalation per key (BUDGET_RETRIES): no budget_s offer after it failed
        return f" (a retry with more budget failed too: {e.budget_ticks / TICKS_PER_SECOND:g}s)"
    return f", or retry with budget_s >= {math.ceil(need_s):g} (it ran out at {e.budget_ticks / TICKS_PER_SECOND:g}s)"


def _walk_tol(v: Any) -> float:
    """``overworld.walk_to``'s tol bounds (WalkParams: 0.2..3.0); a wider DSL tolerance stays in the near() check.
    (Live S1 2026-10-07 01:16: Opus's ``goto target=L2 tol=4`` was rejected by WalkParams and cost a repair call.)"""
    return min(3.0, max(0.2, float(v)))


def _group_gather_item(group: str, view: Any) -> str:
    """The member of an item group to gather: one already held (keeps one wood type), else the first."""
    for m in item_members(group):
        if (inv_count(view, m) or 0) > 0:
            return m
    return item_members(group)[0]


def promised_items(plans: Sequence[StepPlan]) -> set[str]:
    out: set[str] = set()
    for p in plans:
        for e in p.expects:
            if e.expect == "has_item" and e.item:
                out.update(item_members(e.item))
                out.add(e.item)
    return out


__all__ = ["CRITIC_TAGS", "FrameGeometry", "PlannedCall", "Resolved", "StepCompiler", "StepPlan", "TOOL_NEEDS", "cell_key", "inv_count", "promised_items"]
