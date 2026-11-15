"""Segment specifications and the catalogue.

A :class:`SegmentSpec` says how to set a slice of the run up in the practice instance, what the
agent is told (its phase, its declared start kit and the segment goal, which stands in for the
strategist's directive), how it is scored (an oracle-checked :class:`ExitGate`) and how much
in-game time one attempt may spend.

The declared kit comes from the mod's static kit table (``rsg_practice/kits.json`` in the mod
sources), never from the running game: it is what an operator hands a player ("you start with
the portal kit"). The exit gate is evaluated by the arena on oracle ground truth only.
"""

from __future__ import annotations

from pathlib import Path

import json
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.config import PROJECT_ROOT
from rsg.core.knowledge import PhaseId

from .open_floor import BiomeStart, OpenFloor

MOD_RESOURCES = PROJECT_ROOT / "mods" / "rsg-practice" / "src" / "main" / "resources" / "rsg_practice"

ITEM_GROUPS: dict[str, tuple[str, ...]] = {
    "#logs": tuple(f"minecraft:{w}_log" for w in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")),
    "#planks": tuple(f"minecraft:{w}_planks" for w in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak", "crimson", "warped")),
    "#beds": tuple(f"minecraft:{c}_bed" for c in ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")),
    "#boats": tuple(f"minecraft:{w}_boat" for w in ("oak", "birch", "spruce", "jungle", "acacia", "dark_oak")),
}
"""Item groups usable in exit-gate predicates (1.16.1 ids)."""


def expand_items(items: tuple[str, ...]) -> frozenset[str]:
    out: set[str] = set()
    for i in items:
        out.update(ITEM_GROUPS.get(i, (i,)))
    return frozenset(out)


class GatePredicate(BaseModel):
    """One oracle-checked condition."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["inventory_min", "dimension", "alive", "scenario_outcome", "near", "block_is", "health_min", "near_anchor", "dragon_dead"]
    items: tuple[str, ...] = ()  # inventory_min: any of these ids / groups (summed)
    count: int = Field(1, ge=1)
    dimension: str | None = None  # dimension: "minecraft:the_nether" ...
    pos: tuple[float, float, float] | None = None  # near
    radius: float = Field(3.0, gt=0)  # near: horizontal blocks
    block: tuple[int, int, int] | None = None  # block_is
    block_ids: tuple[str, ...] = ()  # block_is: any of
    outcome: str = "success"  # scenario_outcome
    hp: float = 1.0  # health_min
    anchor: str | None = None  # near_anchor: a scenario-record anchor name (structure, bastion, fortress, eye_target, portal_room ...)
    horizontal: bool = True  # near_anchor: horizontal distance only

    @model_validator(mode="after")
    def _shape(self) -> "GatePredicate":
        need = {"inventory_min": self.items, "dimension": self.dimension, "near": self.pos, "block_is": self.block, "near_anchor": self.anchor}
        if self.kind in need and not need[self.kind]:
            raise ValueError(f"gate predicate {self.kind} is missing its argument")
        return self

    def describe(self) -> str:
        if self.kind == "inventory_min":
            return f">= {self.count} of {'|'.join(self.items)}"
        if self.kind == "dimension":
            return f"in {self.dimension}"
        if self.kind == "near":
            return f"within {self.radius} of {self.pos}"
        if self.kind == "block_is":
            return f"block {self.block} is {'|'.join(self.block_ids) or 'air'}"
        if self.kind == "scenario_outcome":
            return f"scenario outcome {self.outcome}"
        if self.kind == "health_min":
            return f"health >= {self.hp}"
        if self.kind == "near_anchor":
            return f"within {self.radius} of scenario anchor {self.anchor}"
        if self.kind == "dragon_dead":
            return "ender dragon killed (seen alive earlier in the attempt)"
        return "alive"


class ExitGate(BaseModel):
    """All ``all_of`` predicates, and at least one ``any_of`` predicate when any are given, must hold at one oracle
    sample (and the player must be alive)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    all_of: tuple[GatePredicate, ...] = ()
    any_of: tuple[GatePredicate, ...] = ()
    fail_on_death: bool = True
    hold_s: float = Field(0.0, ge=0.0)  # the gate must hold this long (wall) before it counts

    def describe(self) -> str:
        parts = [p.describe() for p in self.all_of]
        if self.any_of:
            parts.append("(" + " OR ".join(p.describe() for p in self.any_of) + ")")
        return " AND ".join(parts)

    def predicates(self) -> tuple[GatePredicate, ...]:
        return self.all_of + self.any_of


class ScenarioSetup(BaseModel):
    """How the arena sets the segment up (``scenario.start`` plus optional commands)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario: str
    variant: int = Field(0, ge=0)
    kit: str | None = None  # None: the scenario's own kit
    params: dict[str, Any] = Field(default_factory=dict)
    pre_commands: tuple[str, ...] = ()  # before scenario.start (vanilla or /rsgp, permission level 2)
    post_commands: tuple[str, ...] = ()  # after setup (e.g. "/time set 1000")
    settle_s: float = Field(3.0, ge=0.0)  # wall seconds after setup for chunks and the HUD to settle
    # Site hygiene: scenarios that reuse a site (e.g. portal.lava_pool_cast finds the pool an earlier run
    # used) can inherit what an earlier attempt built there. After scenario.start, every block id listed is
    # replaced with air in a box of +-residue_radius (horizontal) and residue_dy (vertical) around the
    # record's anchor residue_anchor, in this order (portal blocks before their frame).
    residue_anchor: str | None = None
    residue_blocks: tuple[str, ...] = ()
    residue_radius: int = Field(10, ge=1, le=14)
    residue_dy: tuple[int, int] = (-3, 8)
    stop_scenario_after: bool = True  # scenario.stop when the attempt ends (keeps the mod's record clean)
    # after the scenario's placement, teleport to the most open floor near it, away from lava (rsg.live.open_floor)
    open_floor: OpenFloor | None = None
    # before that: open floor in the nearest given biome (/locatebiome; rsg.live.open_floor.BiomeStart)
    biome_start: BiomeStart | None = None
    # Spawn anchors (rsg.live.anchors, docs/ANCHORS.md): with a set named, ``variant`` is the anchor index in
    # that set; the scenario starts on the set's staging variant, then the arena teleports to the anchor and
    # restores its site from the golden snapshot (every attempt starts on the same untouched terrain).
    anchor_set: str | None = None
    anchor_restore: bool = True


class SegmentGoal(BaseModel):
    """The segment goal, submitted to the supervisor as a directive (it stands in for the
    strategist when ``knowledge_mode`` is ``none``; with a strategist it is the opening plan)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    objectives: tuple[dict[str, Any], ...] = ()  # rsg.core.directive.ObjectiveSpec fields
    preferred_skills: tuple[str, ...] = ()
    option_bias: dict[str, float] = Field(default_factory=dict)
    rationale: str = ""


class SegmentSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    setup: ScenarioSetup
    start_phase: PhaseId
    declared_kit: str | None = "scenario"  # "scenario": the scenario's kit; a kit id; None: inventory unknown (pixels must read it)
    declared_extra: dict[str, tuple[str, int]] = Field(default_factory=dict)  # player slot -> (item, count) given by setup commands
    goal: SegmentGoal = Field(default_factory=SegmentGoal)
    exit_gate: ExitGate
    igt_budget_s: float = Field(gt=0)
    wall_budget_s: float | None = None  # None: derived from the IGT budget (pause tier stretches wall time)
    pause_decisions: Literal["never", "slow_arbiters", "always"] = "always"  # pause tier: world frozen while deciding
    knowledge_mode: Literal["none", "phase_cards"] = "none"
    max_steps: int | None = None
    notes: str = ""

    def wall_budget(self) -> float:
        return self.wall_budget_s if self.wall_budget_s is not None else max(120.0, self.igt_budget_s * 6.0 + 60.0)


# --- static mod data ---------------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _kits() -> dict[str, dict[str, Any]]:
    data = json.loads((MOD_RESOURCES / "kits.json").read_text(encoding="utf-8"))
    return {k["id"]: k for k in data["kits"]}


@lru_cache(maxsize=1)
def _scenarios() -> dict[str, dict[str, Any]]:
    data = json.loads((MOD_RESOURCES / "scenarios.json").read_text(encoding="utf-8"))
    items = data["scenarios"] if isinstance(data, dict) else data
    return {s["id"]: s for s in items}


def scenario_definition(scenario_id: str) -> dict[str, Any]:
    try:
        return dict(_scenarios()[scenario_id])
    except KeyError as exc:
        raise KeyError(f"unknown practice scenario {scenario_id!r}") from exc


def kit_player_slot(slot: str) -> str:
    """Mod kit slot -> rsg player slot id (mod ``main.i`` is inventory index 9 + i)."""
    s = slot.lower()
    if s.startswith("main."):
        return f"main.{9 + int(s[5:])}"
    if s.startswith("hotbar.") or s.startswith("armor.") or s == "offhand":
        return s
    raise ValueError(f"kit slot {slot!r} has no fixed player slot (declare it explicitly)")


def load_kit(kit_id: str) -> dict[str, tuple[str, int]]:
    """The kit's slots as ``player slot -> (item, count)`` from the mod's static kit table."""
    try:
        kit = _kits()[kit_id]
    except KeyError as exc:
        raise KeyError(f"unknown practice kit {kit_id!r}") from exc
    out: dict[str, tuple[str, int]] = {}
    for e in kit.get("items", []):
        out[kit_player_slot(e.get("slot") or "any")] = (e["item"], int(e.get("count", 1)))
    return out


def declared_inventory(spec: SegmentSpec) -> dict[str, tuple[str, int]] | None:
    """What the agent is told it starts with (None: nothing declared, pixels must establish it)."""
    if spec.declared_kit is None:
        return None
    kit_id = spec.declared_kit
    if kit_id == "scenario":
        kit_id = spec.setup.kit or scenario_definition(spec.setup.scenario).get("kit") or "none"
    slots = load_kit(kit_id)
    slots.update(spec.declared_extra)
    return slots


# --- the catalogue -----------------------------------------------------------------------------------------

CATALOGUE: dict[str, SegmentSpec] = {}


def register(spec: SegmentSpec) -> SegmentSpec:
    CATALOGUE[spec.id] = spec
    return spec


def get_segment(segment_id: str) -> SegmentSpec:
    if segment_id not in CATALOGUE:
        try:
            import rsg.commander.segments  # noqa: F401 - registers the Commander route segments S2..S6
        except Exception:  # noqa: BLE001 - the catalogue below still answers
            pass
    try:
        return CATALOGUE[segment_id]
    except KeyError as exc:
        raise KeyError(f"unknown segment {segment_id!r}; known: {', '.join(sorted(CATALOGUE))}") from exc


PACE_RULE = (
    " PACE (the header's 'world game time'; earlier runs had stone tools in 2-5 minutes and the iron kit, iron pickaxe, "
    "bucket and flint and steel, in 11-25): stone tools by 5 minutes, the iron kit by 25, the portal lit by 45, the Nether "
    "by 60. Behind a mark, take the faster option that is still safe: a village chest or blacksmith, a cave or ravine "
    "with iron in view, mining down to Y 11-16 (also at night), the nearest lava you have seen rather than a better one."
)
"""The user 2026-10-24: "make sure we are prioritizing progress, i dont want to keep seeing these pace regressions from earlier
runs". The marks come from the oracle records of earlier fresh attempts (RSGW-56's first run had the iron kit at 11 game
minutes; others 20-25); the Nether by 60 is a target, not a measured best (RSG-9 reached it at ~112)."""

LESSONS_RULE = (
    " LESSONS FROM PAST DEATHS (keep progressing: these are the risks that killed earlier runs, not reasons to stop). Nights "
    "in the Overworld: sleep in your bed, or spend the night underground working (mining, smelting) with the way in "
    "sealed; do not travel, hunt or go back for items on the surface at night. Fight one mob at a time, with a weapon and "
    "14+ health; walk away from creepers; wall in rather than fight a group or fight under 10 health, then eat and go on. "
    "Do not linger in dark caves or cobweb mineshafts without a pickaxe and blocks to seal with. Without a weapon or food "
    "(after a respawn, say) do not roam caves at night: dig into a wall, seal it, wait for day, then go up for wood, food "
    "and a weapon by a route you know. In the Nether, fire and lava "
    "kill: do not fight or sprint beside them, and without gold armour block an angry piglin off with cobblestone (or go "
    "back through the portal) instead of fighting it among fires. If 5 minutes of game time bring no new item or "
    "milestone, change the approach."
)
"""What 2026-10-23's deaths taught, kept short and after the route (the user 2026-10-24: "i dont want to overcorrect but i
think getting back to a similar level in priority to our prior-to-this system might be good, with still some new safeties and
stuff but correctly balacned based on what e learned form deaths and runs"). The night before, a 'ZERO DEATHS' rule placed
first in the goal (avoid fights, boxed in all night, heal to 20 under 14) gave ~6 h of Sol runs with 0 deaths and no iron or
lava: nights in wait_ticks, no fight even at full health with an axe, stall warnings dismissed. The deaths it came from:
fights at 12 HP or with no weapon, a spider in a cobweb mineshaft, night travel and item recovery, a creeper at 3 HP.
The Nether sentence: 2026-10-24 i1 (Opus), no gold on, fought an angry piglin at 19 HP beside netherrack fires; the fight
walked it into a fire, 19 -> 7, and the burning killed it (the fight gate now also refuses fire).
The respawn sentence: 2026-10-25 i1 died three times in the caves round its cave-floor bed after respawning with nothing:
a creeper at 2 HP, then zombies with skeletons at night, roaming unarmed with no food each time."""

register(
    SegmentSpec(
        id="smoke.chop_tree",
        title="Smoke: chop one tree from a structureless spawn",
        setup=ScenarioSetup(scenario="spawn.structureless", variant=0, post_commands=("/time set 1000",), settle_s=6.0, anchor_set="s1_clean"),
        start_phase=PhaseId.OVERWORLD_KIT,
        goal=SegmentGoal(
            objectives=({"kind": "skill", "target": "overworld.gather", "params": {"item": "minecraft:oak_log", "count": 1}, "priority": 8},),
            rationale="Segment goal: one log from the nearest tree.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("#logs",), count=1),)),
        igt_budget_s=120.0,
        notes="2-minute harness smoke: setup, the coded scheduler, overworld.gather on the PixelBody, oracle scoring.",
    )
)

register(
    SegmentSpec(
        id="S1_wood_to_stone",
        title="S1: wood to stone tools from a fresh structureless spawn",
        setup=ScenarioSetup(scenario="spawn.structureless", variant=0, post_commands=("/time set 1000",), settle_s=6.0, anchor_set="s1_clean"),
        start_phase=PhaseId.OVERWORLD_KIT,
        goal=SegmentGoal(
            objectives=(
                {
                    "kind": "skill",
                    "target": "overworld.craft_kit",
                    "params": {"items": {"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1}, "gather": True},
                    "priority": 9,
                },
            ),
            rationale="Segment goal: logs, crafting table, wooden pickaxe, cobblestone, then a stone pickaxe and a stone axe.",
        ),
        exit_gate=ExitGate(
            all_of=(
                GatePredicate(kind="inventory_min", items=("minecraft:stone_pickaxe",), count=1),
                GatePredicate(kind="inventory_min", items=("minecraft:stone_axe",), count=1),
            )
        ),
        igt_budget_s=600.0,
        notes="Empty inventory, daytime. The coded scheduler runs overworld.craft_kit with gather on: the goal graph's plan, re-read and re-planned after every step.",
    )
)


register(
    SegmentSpec(
        id="S1b_iron_kit",
        title="S1b: iron kit (bucket, flint and steel) from a structureless spawn with the S1 exit kit",
        setup=ScenarioSetup(
            scenario="spawn.structureless",
            variant=0,
            kit="night",  # stone axe, stone pickaxe, 32 cobblestone, bed, 8 bread (the closest static kit to the S1 exit)
            post_commands=("/time set 1000", "/give @p minecraft:crafting_table 1", "/give @p minecraft:oak_log 4"),
            settle_s=6.0,
            anchor_set="s1_clean",
        ),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit="night",
        declared_extra={"hotbar.4": ("minecraft:crafting_table", 1), "hotbar.5": ("minecraft:oak_log", 4)},
        goal=SegmentGoal(
            objectives=(
                {
                    "kind": "skill",
                    "target": "overworld.craft_kit",
                    "params": {"items": {"minecraft:bucket": 1, "minecraft:flint_and_steel": 1}, "gather": True},
                    "priority": 9,
                },
            ),
            rationale=(
                "Segment goal: 4 iron ore (exposed in caves, ravines or cliffs, else the phase table's staircase "
                "fallback to Y 40-50 and strip-mine; iron generates anywhere at Y 0-63), a furnace from the cobblestone, "
                "wood or coal as fuel, 4 iron ingots, a bucket, gravel for flint, then flint and steel."
            ),
        ),
        exit_gate=ExitGate(
            all_of=(
                GatePredicate(kind="inventory_min", items=("minecraft:bucket", "minecraft:water_bucket", "minecraft:lava_bucket"), count=1),
                GatePredicate(kind="inventory_min", items=("minecraft:flint_and_steel",), count=1),
            )
        ),
        igt_budget_s=600.0,
        notes="Night stage 2 (2026-10-07). Kit 'night' + a crafting table and 4 oak logs given by /give (hotbar.4, hotbar.5) stands in for the S1 exit kit.",
    )
)


# --- the route tour (2026-10-06): one segment per part of the game, plus a full run from spawn -----------------
# Each starts from a practice scenario (its kit is the declared kit), submits the part's goal in the supervisor's
# terms (phase-card milestones + low-priority card skills without a milestone; the Claude strategist with phase_cards replaces it once it
# answers) and is scored by the oracle only. Budgets are IGT; think pauses freeze ticks in TRAINING.


def _ms(*ids: str, top: int = 9) -> tuple[dict[str, Any], ...]:
    """Milestone objectives in order of priority (the first is the most urgent)."""
    return tuple({"kind": "milestone", "target": m, "priority": max(1, top - i)} for i, m in enumerate(ids))


def _sk(*skills: str, priority: int = 3) -> tuple[dict[str, Any], ...]:
    """Skill objectives for card skills that carry no milestone of their own (low priority). Preferred
    skills are not used: the DirectiveGate keeps only skills already offered, and none are at submit time."""
    return tuple({"kind": "skill", "target": n, "priority": priority} for n in skills)


_DRAGON_DEAD = ExitGate(all_of=(GatePredicate(kind="dragon_dead"),))

register(
    SegmentSpec(
        id="S2_portal",
        title="S2: cast and light a nether portal at a surface lava pool, then enter it",
        setup=ScenarioSetup(scenario="portal.lava_pool_cast", variant=0, settle_s=6.0, residue_anchor="pool",
                            residue_blocks=("minecraft:nether_portal", "minecraft:fire", "minecraft:obsidian")),
        start_phase=PhaseId.PORTAL,
        goal=SegmentGoal(
            objectives=_ms("portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether") + _sk("portal.prepare_pool",),
            rationale="Segment goal: a lava pool is about 6 blocks ahead. Bucket-cast the portal frame, light it with flint and steel, then step into the portal.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dimension", dimension="minecraft:the_nether"),)),
        igt_budget_s=300.0,
        knowledge_mode="phase_cards",
        notes="Kit portal_cast (bucket, water bucket, dirt, pickaxe, flint and steel, cobble, bed, chest, food, shield). No registered skill walks into a lit overworld portal (milestone portal.entered_nether has no skill).",
    )
)

register(
    SegmentSpec(
        id="S3_nether_find",
        title="S3: from a fresh Nether arrival, locate and reach a bastion or a fortress",
        setup=ScenarioSetup(scenario="nether.structure_search", variant=0, settle_s=8.0),
        start_phase=PhaseId.NETHER_SEARCH,
        goal=SegmentGoal(
            objectives=_ms("nether.portal_walled", "nether.bastion_bearing", "nether.fortress_bearing") + _sk("nether.travel",),
            rationale="Segment goal: secure the arrival portal, then find a bearing to a bastion or a fortress and travel to it.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="near_anchor", anchor="structure", radius=48.0),)),
        igt_budget_s=600.0,
        knowledge_mode="phase_cards",
        notes="Scenario nether.structure_search = nether.arrival plus scoring anchors for the nearest bastion and fortress (anchor 'structure' = the nearer). Gate: within 48 blocks (horizontal) of it. Kit nether_entry has no gold, so the phase's gold-boots condition is not part of the gate.",
    )
)

register(
    SegmentSpec(
        id="S4a_bastion_gold_barter",
        title="S4a: barter 16 gold blocks with piglins for ender pearls",
        setup=ScenarioSetup(scenario="pearls.barter_booth", variant=0, settle_s=8.0),
        start_phase=PhaseId.PEARLS,
        goal=SegmentGoal(
            objectives=_ms("pearls.booth_built", "pearls.pearls_12", "pearls.pearls_14"),
            rationale="Segment goal: build a barter booth next to the piglins, throw gold, collect at least 12 ender pearls (14 for the phase gate).",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=900.0,
        knowledge_mode="phase_cards",
        notes="Kit pearls_barter (gold boots on, 16 gold blocks). 3 adult piglins. Gate 12 pearls (the phase's 14 is reported from the final inventory).",
    )
)

register(
    SegmentSpec(
        id="S4a0_bastion_loot",
        title="S4a (bastion): approach a bridge bastion and loot the chalice gold",
        setup=ScenarioSetup(scenario="bastion.bridge", variant=0, settle_s=8.0),
        start_phase=PhaseId.PEARLS,
        goal=SegmentGoal(
            objectives=_ms("pearls.bastion_type_known") + _sk("nether.bridge_chalice", "nether.reachable_gold"),
            rationale="Segment goal: classify the bastion ahead (a bridge bastion), then take the gold blocks of the bridge chalice without angering piglins.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:gold_block",), count=16),)),
        igt_budget_s=600.0,
        knowledge_mode="phase_cards",
        notes="Kit bastion_approach (gold boots on, no gold). Gate: 16 gold blocks (the scenario's bridge success). bastion.housing cannot start in the practice world 'New World': no housing bastion within 64 chunks (structures.locate 2026-10-07: bridge at 34 blocks, stables, treasure at 750).",
    )
)

register(
    SegmentSpec(
        id="S4b_fortress_blaze",
        title="S4b: from fortress bricks near a blaze spawner, get 7 blaze rods",
        setup=ScenarioSetup(scenario="fortress.blaze_bunker", variant=0, settle_s=8.0),
        start_phase=PhaseId.FORTRESS,
        goal=SegmentGoal(
            objectives=_ms("fortress.bunker_built", "fortress.rods_7") + _sk("nether.fortress_approach",),
            rationale="Segment goal: approach the blaze spawner about 24 blocks ahead, build a bunker beside it and kill blazes until 7 rods.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7),)),
        igt_budget_s=900.0,
        knowledge_mode="phase_cards",
        notes="Kit fortress (gold boots on, 14 pearls, water bucket, shield).",
    )
)

register(
    SegmentSpec(
        id="S5a_eyes",
        title="S5a: throw eyes, triangulate and walk to the stronghold (1000 blocks out)",
        setup=ScenarioSetup(scenario="exit.eye_triangulation", variant=0, settle_s=6.0),
        start_phase=PhaseId.EXIT_LOCATE,
        goal=SegmentGoal(
            objectives=_ms("exit.throw_1", "exit.throw_2", "exit.estimate", "exit.eye_sank") + _sk("endgame.throw_and_align",),
            rationale="Segment goal: throw an eye, measure its bearing, move sideways and throw again, estimate the stronghold, travel there until a thrown eye sinks.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="near_anchor", anchor="eye_target", radius=12.0),)),
        igt_budget_s=1200.0,
        knowledge_mode="phase_cards",
        notes="Kit eye_throw (14 eyes). Gate: within 12 blocks (horizontal) of the eye target (an eye sinks there in 1.16.1).",
    )
)

register(
    SegmentSpec(
        id="S5b_stronghold_entry",
        title="S5b: dig into the stronghold above the starter staircase and find the portal room",
        setup=ScenarioSetup(scenario="stronghold.entry", variant=0, settle_s=6.0),
        start_phase=PhaseId.STRONGHOLD,
        goal=SegmentGoal(
            objectives=_ms("stronghold.entered", "stronghold.portal_room") + _sk("endgame.stronghold_backtrack",),
            rationale="Segment goal: get into the stronghold and search the corridors for the portal room.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="near_anchor", anchor="portal_room", radius=6.0, horizontal=False),)),
        igt_budget_s=600.0,
        knowledge_mode="phase_cards",
        notes="Kit stronghold (12 eyes, bow, beds, chest, obsidian). Start on the surface above the starter staircase; nothing dug yet (endgame.dig_to_stronghold is an exit_locate card skill, not offered in the stronghold phase).",
    )
)

register(
    SegmentSpec(
        id="S5c_portal_room",
        title="S5c: portal room: break the spawner, fill frames, bed and chest, activate and enter",
        setup=ScenarioSetup(scenario="stronghold.portal_room", variant=0, settle_s=6.0),
        start_phase=PhaseId.STRONGHOLD,
        goal=SegmentGoal(
            objectives=_ms("stronghold.spawner_broken", "stronghold.frames_filled_but_one", "stronghold.respawn_set", "stronghold.portal_active"),
            rationale="Segment goal: break the silverfish spawner, fill all frames but one, set the respawn with a bed, place the chest, fill the last frame and jump in.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dimension", dimension="minecraft:the_end"),)),
        igt_budget_s=600.0,
        knowledge_mode="phase_cards",
        notes="Kit stronghold. Gate: in the End.",
    )
)

register(
    SegmentSpec(
        id="S6_end_dragon",
        title="S6: from the End obsidian platform, reach the island and kill the dragon",
        setup=ScenarioSetup(scenario="end.arrival", variant=0, settle_s=8.0),
        start_phase=PhaseId.END_ARRIVAL,
        goal=SegmentGoal(
            objectives=_ms("end.inside_ring", "dragon.first_perch", "dragon.killed"),
            rationale="Segment goal: bridge from the platform to the main island and get inside the pillar ring, then kill the dragon at the perch (beds or melee).",
        ),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=1200.0,
        knowledge_mode="phase_cards",
        notes="Kit dragon (bow, 48 arrows, 3 beds, obsidian). Variant 0 = open platform. Gate: state.dragon says killed, after the arena saw it alive.",
    )
)

register(
    SegmentSpec(
        id="S6p_dragon_perch",
        title="S6p: crystals gone, dragon landing on the fountain: kill it",
        setup=ScenarioSetup(scenario="end.dragon_perch", variant=0, settle_s=8.0),
        start_phase=PhaseId.DRAGON,
        goal=SegmentGoal(
            objectives=_ms("dragon.first_perch", "dragon.killed") + _sk("endgame.perch_bed", "endgame.perch_melee"),
            rationale="Segment goal: the crystals are gone and the dragon is landing. Bed it at the perch (or melee it) until it dies.",
        ),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=420.0,
        knowledge_mode="phase_cards",
        notes="Kit dragon. Player at (6, surface, 6), dragon in phase landing with 200 HP.",
    )
)

register(
    SegmentSpec(
        id="S6c_dragon_crystals",
        title="S6c: dragon fight start with all crystals intact: clear crystals and kill the dragon",
        setup=ScenarioSetup(scenario="end.crystals_intact", variant=0, settle_s=8.0),
        start_phase=PhaseId.DRAGON,
        goal=SegmentGoal(
            objectives=_ms("dragon.crystals_cleared", "dragon.first_perch", "dragon.killed") + _sk("endgame.perch_bed",),
            rationale="Segment goal: shoot the crystals (pillar up for caged ones), then kill the dragon at the perch.",
        ),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=900.0,
        knowledge_mode="phase_cards",
        notes="Kit dragon. Player at (20, surface, 20).",
    )
)

END_BEDS = ("/replaceitem entity @p container.14 minecraft:bow 1", "/replaceitem entity @p container.15 minecraft:water_bucket 1",
            "/replaceitem entity @p hotbar.1 minecraft:white_bed 1", "/replaceitem entity @p hotbar.3 minecraft:white_bed 1",
            "/replaceitem entity @p hotbar.7 minecraft:white_bed 1", "/replaceitem entity @p container.10 minecraft:white_bed 1",
            "/replaceitem entity @p container.12 minecraft:white_bed 1", "/replaceitem entity @p container.13 minecraft:white_bed 1",
            # the user 2026-11-06: assume a pumpkin head (no enderman look avoidance) and pearl in at the perch
            "/replaceitem entity @p container.11 minecraft:stone_axe 1", "/replaceitem entity @p hotbar.0 minecraft:ender_pearl 4",
            "/replaceitem entity @p armor.head minecraft:carved_pumpkin 1",
            # 2026-11-07 END-42: the runs now last 45+ minutes; it ate all 20 beef and, with no food, could not heal
            "/replaceitem entity @p container.20 minecraft:cooked_beef 64")
"""The dragon kit rearranged for the one-cycle: 7 beds, 4 of them in the hotbar (0-based 1, 3, 4, 7: slots 2, 4, 5, 8 as
the hotbar action numbers them; bed_bomb uses hotbar beds)
and 3 in the inventory, the bow and the water bucket moved to the inventory: what a run that kept the village's beds
carries into the End (the user 2026-10-30: save beds from the village spawn for the one-cycle)."""

END_ONE_CYCLE_GOAL = (
    "You are on the obsidian platform at the edge of the End (about 100, 49, 0), just arrived, with (hotbar slots "
    "numbered 1-9 as for the hotbar action): 7 beds (hotbar 2, 4, 5 and 8, three more in the inventory), 4 obsidian "
    "(hotbar 6), 128 cobblestone (hotbar 3 and the inventory), an iron pickaxe (hotbar 7), 4 ENDER PEARLS (hotbar 1), 20 "
    "cooked beef (hotbar 9) and 64 more in the inventory (move a stack to hotbar 9 when it runs low), a stone axe, a bow, arrows and a water bucket in the inventory, a shield in the offhand and "
    "a CARVED PUMPKIN worn on your head (its frame darkens the screen's edges; the middle stays clear). The HUD "
    "cannot tell beds apart (it reads them as unknown or as another block): leave them in hotbar 2, 4, 5 and 8 and "
    "always give bed_bomb their slots (bed_bomb n=3 slots=2,4,5,8); never swap a bed into the offhand. GOAL: kill the "
    "ender dragon in ONE CYCLE: beds at its first perch on the fountain. "
    "THE END: endermen stand all over the island. The PUMPKIN you wear means looking at them never angers them: look "
    "wherever you need (level at the fountain, up at the dragon, down at the ground). Calm endermen teleport about on "
    "their own ('Enderman vwoops') and walk right past you: NEVER hit one (a hit makes it angry for good; END-9 struck a "
    "calm one that had teleported beside it and that one killed it). Only one that has hurt you is angry: then fight it "
    "with the axe (inventory) and shield until it dies (40 HP). Never walk toward the void at the island's edge. The fountain is the bedrock pillar in the middle of the "
    "island at x 0, z 0 (its height differs by world; F3 shows it when you are there), in a one-block-deep pit ringed by "
    "bedrock, among the tall obsidian pillars with the crystals on top: leave the crystals alone. "
    "THE DRAGON: it circles the pillars. Each time it finishes a lap it may come down to perch on top of the fountain "
    "(1 chance in crystals+3: a few minutes with all ten crystals). In between it sometimes swoops at you and spits "
    "fireballs that leave PURPLE clouds on the ground: never stand in purple (dragon's breath: about 3 hearts a second). "
    "A cloud is a flat disk half a block thick at the height it formed: on the ground where the fireball burst, or at "
    "YOUR FEET when it burst within 4 blocks of you (vanilla moves it onto you). A fireball flies at where you stood when "
    "it was shot, so THE BEST DEFENCE IS MOVING: the moment the subtitles say the dragon shoots, sprint 6+ blocks "
    "sideways (across its line), and the burst lands behind you with its cloud. If a cloud is already under you: sprint "
    "out 6+ blocks at once (move keys=forward,sprint ticks=25), toward a clear side (breath_check names them) or away "
    "from the dragon when none is clear. NEVER pillar in a cloud: each breath tick knocks you away from the dragon, and "
    "one during the jump carries you off the block (END-17, END-19, END-20 died so); stepping down off a pillar or ledge also leaves a disk at its top. When it perches its body sits on the pillar and its head hangs low, about 6-7 blocks out "
    "from the pillar; it may land facing away and turns its head toward the nearest player only in short windows between "
    "roars and 10-second breaths of purple flame onto the ground in front of its head, so turning to you can take 10-30 "
    "seconds; while a player is within 20 blocks it stays (up to four breaths); otherwise after 5 seconds it CHARGES straight at the "
    "nearest player within 150 (END-45 sat watching 30 out: the charge flung it 53 blocks onto a tower; the wing flings of "
    "END-35 and END-41 came the same way). So at a perch: in within its 20 at once, or, if you cannot get there, sprint "
    "8+ blocks sideways across the line to the fountain about 4 seconds after it sits. "
    "Arrows do nothing to a perched dragon. "
    "BEDS: a bed used in the End explodes (power 5): one just under the perched dragon's head takes 40-60 of its 200 HP; "
    "a blast less than half a second after the last does not hurt it again. It flies off a perch once it has taken more "
    "than 50 there (its head lifts as it goes: one more bed half a second later still takes ~40), and between perches the "
    "crystals heal it back to full. So a perch is ONE BURST: a first bed of about 45 (it stays), a strong one (it lifts "
    "off), one more as it rises: bed_bomb n=3 does exactly that. Before the perch put beds in the hotbar (after bed_setup "
    "the hotbar needs only beds, the pickaxe and food). If it survives a perch, shoot the crystals you can hit FROM THE "
    "GROUND with the bow before the next one; never pillar up beside a tower (fireballs and falls killed you there). The "
    "same blast takes most of your health unless solid blocks hide the bed from your whole body: that is the obsidian. "
    "TWO ACTIONS DO THE EXACT PART (coordinates are relative to the pillar at x 0, z 0): bed_setup, standing on the ground "
    "in the cell 4 east and 2 south of the pillar (F3 x 4.2-4.8, z 2.2-2.8), stands a two-high obsidian column on the "
    "ground 5 east, 1 south and a shield obsidian on the ground 4 east, 0 south. bed_bomb n=3, standing in the pit cell 2 "
    "east of the pillar on its east-west line (F3 x 2.2-2.8, z 0.2-0.8, one block lower than the ground), fires the "
    "three beds half a second apart (one on the ground, two floating beside the column), each costing you about half a "
    "heart behind the shield. "
    "A cloud grows from 3 to 7 blocks wide over 30 seconds, and lies where you stood when it was shot: after a dodge, do "
    "not go back there for 30 s (END-49 dodged a shot cleanly, walked back to its spot into the cloud, 20 -> 3 -> dead). After a shot or a "
    "hit wait_perch looks all round for the purple by itself and says which ways are clear: dodge that way (breath_check "
    "does the same look whenever you want it, at no game time). "
    "THE PLAN: (1) Get to the fountain on the SURFACE, where the fountain can see you. The dragon decides only once "
    "whether it can see you: the first time it sits on the fountain with you within 150 blocks, if you are underground "
    "or behind a tower then, it never sees you again and every later perch ends after 5 seconds (END-8). So if the "
    "platform is inside the end stone, go straight up to the surface (stairs up), never tunnel. The platform and the "
    "line z 0 from x 100 to x 45 are behind the obsidian tower that stands on that line about 42 east of the pillar, so "
    "the way is off that line to z 12, then west along z 12. END_ROUTE DOES THAT WHOLE WAY IN ONE ACTION: from the "
    "platform (on the surface) it walks south to z 12 and west along it to 22 east of the pillar, sprinting, bridging "
    "gaps and drops at your height with cobblestone and digging stairs up through rises by itself (cobblestone in the "
    "hotbar). It stops at once if you are hit, shot at or stand in breath: deal with that (dodge, eat), then end_route "
    "again. Do not walk the way by hand in small moves (11-12: 38 actions and 12 minutes, a fireball on the way). "
    "It swoops at you wherever you "
    "are, less often the farther you are from the fountain (END-27 was shot at 95 out, by the platform), and the island's "
    "edge comes at 60-100 out (END-23 ran east from the towers in one 130-tick sprint and fell off it, y 58 -> 30): out "
    "there move in short moves of 20-30 ticks, looking each time. Within 20 blocks of the pillar you are in the perched dragon's reach: before "
    "walking in, look at the fountain; go in only while the dragon is away circling the pillars (not on the pillar, not "
    "gliding in low) and no purple is on the ground near it, else wait_perch where you are and look again. "
    "(2) goto_cell x=4 z=2, then bed_setup. If it fails, fix what it names and run bed_setup again; never place the "
    "column or the shield by hand (END-49 hand-placed the shield a block too high and every bed_bomb then aimed into it). (3) Back off east along the pillar's east-west line (z about 0) to a watch "
    "spot on flat open ground 25-30 blocks east of the pillar, ON THE GROUND (END-14, 16, 17 died on watch pillars), "
    "8+ blocks from any obsidian tower (a tower beside you blocks the way out of a cloud: END-31 died against one), "
    "face the fountain, and wait with wait_perch ticks=60 "
    "again and again (every wait in the End comes back the moment it shoots or hurts you: then sprint 8+ blocks sideways "
    "at once). Why there: each lap it may swoop at you, about every other lap at 20 blocks from the fountain, one in three "
    "at 25-30, about one in eight at 95 (and it shoots only when it is within 64 of you and sees you), and it lands from the far side with its head "
    "toward you: low over the column; from there 5-10 blocks of sprinting put you within its 20 (END-11 waited 35-40 out and was 20.5 away when its 5 seconds ran out). Never roof yourself in while WAITING (END-8: hidden, it landed, saw no one and left after 5 s; a swoop at a player it cannot see never ends, so it never comes down): dodge in the open, eat in the open. UNDER 12, HEAL FAR AND MOVING: go away "
    "from the fountain in short moves of 20-30 ticks (looking each time: the island's edge) to 50-70 out, where it "
    "swoops far less often, keep every wait_perch short and dodge each shot, eat as you go, and come back at 18+. Not "
    "in a shelter: a burst within 4 blocks puts its cloud on you, walls or not, and a cloud in a one-block box kills "
    "(END-26, 36, 38 and 39 died in shelters; END-20, 21, 22 and 24 died standing still hurt near the fountain). Only "
    "at 4 health or less with a shot just heard, shelter window=false for a few seconds, and break out at once "
    "(mine_target a wall, then sprint 6+) if you are hurt inside. Never dig stairs down to hide (END-34: stairs dy=-3 took 7 s in the open, hit 9 -> 5 -> dead). A missed perch costs minutes; a death costs the run. wait_perch comes back PERCHED the moment it hears the dragon sitting (its fast "
    "wingbeat): then get in at once. Each time also look at the fountain: the MOMENT the dragon glides in low toward "
    "it or spirals down onto it (purple puffs at its head), get to the pit at once, without waiting to be sure (if it "
    "was a swoop, dodge then). TWO WAYS IN: pearl_in throws an ender pearl in a steep lob that lands you in the pit "
    "(~4.5 s of flight from 12-36 blocks out, 5 damage). It comes down almost straight onto the pit, and once the dragon "
    "is over the pillar its body (5 wide, from 4 blocks above the pit floor) covers the whole pit: the pearl strikes it "
    "and puts you in the air beside its wings (END-20 threw as the dragon spread its wings low over the column: flung "
    "24 blocks out). So THROW IT EARLY, the moment you see the dragon turn in toward the fountain while it is still well "
    "out (from there it needs 15-30 s to sit), so the pearl is down before the dragon is over the pillar; never once it "
    "is low over the column or sitting. If it is already low over the column: run_in (one action: it sprints the north lane round the craters, over the ring at x 1 z -3, into the pit, and crouches). It stays only if it sees you within 20 blocks within 5 seconds of landing (15-20 blocks of sprinting is 3 "
    "seconds); when you come within 20 after it has sat a second or so, it roars at you without turning. RUN IN ONLY FROM THE EAST: it sits facing the player it saw, roars at "
    "you as you come within 20, then breathes flame onto the ground in front of its head, so from anywhere but east its "
    "head turns your way, away from the beds, and the flame lands on your way in (END-50 sat watched from the north, ran "
    "in, met the flame on the north lane, 20 -> 4 -> dead): at a perch caught off the east line, dodge sideways and get "
    "back east for the next one; never run into its flame. BE IN THE PIT "
    "BEFORE IT SITS: run in while it is still gliding or spiralling down (END-11's first perch: in the pit during the "
    "landing, then a 69-damage burst); once it sits, its wings shove you back off the ground around the pillar, and its "
    "breath, the fire and the craters of earlier blasts kept END-11 out of the pit for a whole perch. "
    "ITS WINGS: while it sits, its wings shove anyone whose body is up at the ground's level within about 6 blocks of "
    "its body (10 to the sides); the shove builds up unseen and the next hit you take releases it all at once (END-11 "
    "was thrown 60 blocks into the air and died of the fall). THE PIT IS THE SAFEST SPOT: the shove reached the pit floor in none of 9 bench perches (the ground round the ring: 87% of sitting ticks, 3-5% while it lands, so run in then), but once (END-10) it did: stay crouched there. In the pit "
    "never go up a block while it is over the pillar: no jump, no pillar (a breath cloud in the pit during a perch: move "
    "to a clear pit cell instead); stay crouched (sneak on) while you wait; bed_bomb stands you up only for the burst. "
    "(4) In the pit, crouched, wait for its ROAR (wait_perch comes back PERCHED; never bomb while it is still landing: END-11's "
    "first bed then took 2), then look east and up (pitch about -30): if its head hangs low over the column, bed_bomb "
    "n=3 slots=2,4,5,8 at once (before its first breath). If its head is elsewhere, stay in the pit (outside its breath) and wait_perch: it turns toward you between "
    "breaths; at each roar look again. Eat if you fall under 12. (5) When it dies the fountain fills with the black exit "
    "portal: wait for the death animation to end, then walk in."
)


def _landing_goal() -> str:
    """END_ONE_CYCLE_GOAL's ground rules (the kit, endermen, the fountain, fireballs and clouds, the perch, the way in,
    waiting and healing) with the landing strike in place of the perch bomb (research loop 2026-11-08,
    docs/END_RESEARCH.md: beds that go off while the dragon is LANDING, each as its head comes back near the pillar's
    top, killed it in 6-7 in 50 of 50 bench landings; their knockback holds it in the landing, uncapped)."""
    g = END_ONE_CYCLE_GOAL
    head = g[: g.index("BEDS: a bed used in the End explodes")]
    head = head.replace("leave them in hotbar 2, 4, 5 and 8 and always give bed_bomb their slots (bed_bomb n=3 slots=2,4,5,8)",
                        "keep at least one in the hotbar; landing_bomb loads the others from the inventory by itself (pick block)")
    head = head.replace("GOAL: kill the ender dragon in ONE CYCLE: beds at its first perch on the fountain.",
                        "GOAL: kill the ender dragon in ONE LANDING: beds while it is coming down onto the fountain, before it sits.")
    arrive = g[g.index("THE PLAN: (1)"): g.index("(2) goto_cell x=4 z=2")]
    clouds = g[g.index("A cloud grows from 3 to 7 blocks wide"): g.index("THE PLAN: (1)")]
    wait = g[g.index("(3) Back off east"): g.index("TWO WAYS IN:")].replace("(3) ", "(3) Then ")
    ways = g[g.index("TWO WAYS IN:"): g.index("RUN IN ONLY FROM THE EAST")]
    ways = ways.replace("run_in (one action: it sprints the north lane round the craters, over the ring at x 1 z -3, into the pit, and crouches)",
                        "run_in x=1 z=2 (one action: it sprints the north lane round the craters, over the ring at x 1 z -3, into the pit, round the wall into the strike's cell)")
    method = (
        "BEDS: a bed used in the End explodes (power 5). While the dragon is LANDING (gliding down onto the fountain, purple "
        "puffs at its head, not yet sitting), a bed that goes off with its head within about 4 blocks takes 25-50 of its "
        "200 HP and the blast PUSHES IT BACK OUT: it comes in again, is pushed again, and sits only once the blasts stop. "
        "Damage taken while it lands does not count toward the 50 that make a SITTING dragon fly off, so 6-7 well-timed beds "
        "in one landing kill it. Once it has sat it is too late for that: keep the beds for its next landing. TWO ACTIONS "
        "DO THE EXACT PART (relative to the pillar at x 0, z 0): landing_setup, standing in the pit cell 1 east and 2 south "
        "of the pillar (F3 x 1.2-1.8, z 2.2-2.8, one block lower than the ground), stands a two-high obsidian wall in the pit "
        "cell just north of you (1 east, 1 south): behind it each blast costs you 2-3. landing_bomb, from that cell, places a "
        "bed floating beside the pillar's top block (its pillow 1 east and 1 north of the pillar, at the top's height) and "
        "clicks it, loading the next bed by pick block. It works ARMED: landing_bomb arm=true leaves a bed waiting there, "
        "and each landing_bomb then clicks the waiting bed at once (its head moves a block a tick: placing at the strike "
        "itself comes too late) and puts the next one in place. "
    )
    plan2 = ("(2) goto_cell x=1 z=2, then landing_setup (2 obsidian). If it fails, fix what it names and run it again; never "
             "place the wall by hand. Do not arm a bed yet: a bed left waiting beside the pillar's top is broken by its head "
             "each time it sits (END-58 lost 4 of 7 beds that way); landing_strike arms one itself when it starts. ")
    wait_cell = (
        "(3) WAIT IN THAT CELL, crouched (sneak on), with wait_perch ticks=60 again and again. Do not back off east to a "
        "watch spot: from 25-30 out the way in took 12-22 seconds of a landing that lasts about 15 (END-58 and END-59 "
        "reached the cell with the dragon already sitting or about to), while the cell behind the wall stays out of the "
        "sitting dragon's flame (END-58 waited there about an hour through several sits at 18-20 health; END-59 too). "
        "Every wait in the End comes back the moment it shoots or hurts you: on 'Dragon shoots' or a purple cloud next to "
        "you, sprint 8+ blocks out at once (east or south, onto the ring and the ground beyond), and stay out while its "
        "cloud lasts: a fireball's cloud lies in the pit for up to 30 seconds and grows, and the pit is where it lands "
        "(END-60 dodged, came straight back into the cloud with goto_cell and died, 14 -> 0). Wait 8-12 blocks out with "
        "wait_perch ticks=40 and breath_check, and go back into the cell (goto_cell x=1 z=2, sneak on) only once "
        "breath_check shows no purple in the pit. If a LANDING comes while the pit still holds a cloud, do not go in: "
        "let that landing pass. "
        "UNDER 12, HEAL FAR AND MOVING: go away from the fountain in short moves of 20-30 ticks (looking each time: the "
        "island's edge) to 50-70 out, eat as you go, and come back to the cell at 18+ (run_in x=1 z=2 from the east). Never "
        "roof yourself in, never a shelter (a cloud in a one-block box kills). "
    )
    strike = (
        "(4) THE STRIKE: the MOMENT wait_perch comes back LANDING (its wingbeat quickens as it slows over the fountain, 10-15 "
        "s before it sits: a PERCHED report is too late for this), or you see it glide down onto the fountain (purple puffs "
        "at its head), landing_strike at once from the cell. If you are out of the cell, run_in x=1 z=2 first (from the "
        "east). NEVER pearl_in at a landing: its body is already over the pit, the pearl hits it and flings you (END-56 was "
        "thrown 50 blocks up onto a tower and died there). landing_strike does the whole strike for you (a head detector watches tick by tick and fires the "
        "waiting bed each time the head comes over the pillar's top, putting the next in place, until the dragon dies, the "
        "beds run out or the landing is over). Only if it says there is no detector: look_abs yaw=166 pitch=-42 "
        "(the pillar's top in the crosshair) and watch it come down with wait_ticks 4 again and again. Each time its HEAD (the "
        "dark head with purple eyes, big magenta specks round it) is right over the pillar's top, just above and to the "
        "right of your crosshair and close, landing_bomb at once (it clicks the waiting bed). Then keep watching in 4-tick steps: it is pushed out and "
        "comes back within 1-3 seconds; strike again each time its head is back over the pillar's top (at least half a "
        "second after the last). A strike while its head is still far out over the ring only wastes a bed. If it sits "
        "instead (the fast wingbeat, it roars at you), stop striking and stay crouched in the cell: its flame lands in front "
        "of its head, not behind the wall; it flies off after a while; keep the beds for its next landing. Eat if you fall "
        "under 12. (5) When it dies the fountain fills with the black exit portal: wait "
        "for the death animation to end, then walk in."
    )
    # the wait in the strike's cell replaced the one-cycle's watch spot 25-30 east and its two ways in (2026-11-08 morning,
    # END-58 and END-59: the run in from the watch spot took 12-22 s of a ~15 s landing; docs/END_RESEARCH.md Q2)
    del wait, ways
    return (head + method + clouds + arrive + plan2 + wait_cell + strike).replace("low over the column", "low over the pillar")


END_LANDING_GOAL = _landing_goal()

register(
    SegmentSpec(
        id="END_one_cycle",
        title="End practice: from the End's obsidian platform with 7 beds, kill the dragon in one cycle (beds at its first perch)",
        # the user 2026-10-30: dedicate one instance to a strong End harness: one-cycle with beds saved from the village, no
        # enderman looks, avoid the dragon's breath, watch for the perch, set up two obsidian at the fountain and wait safely.
        # end.arrival with platform "natural": a vanilla 1.16.1 platform, the fight untouched (every crystal standing).
        setup=ScenarioSetup(scenario="end.arrival", variant=0, kit="dragon", settle_s=8.0, params={"platform": "natural"},
                            post_commands=END_BEDS),
        start_phase=PhaseId.END_ARRIVAL,
        declared_kit="scenario",
        declared_extra={"main.14": ("minecraft:bow", 1), "main.15": ("minecraft:water_bucket", 1), "hotbar.1": ("minecraft:white_bed", 1),
                        "hotbar.3": ("minecraft:white_bed", 1), "hotbar.7": ("minecraft:white_bed", 1), "main.10": ("minecraft:white_bed", 1),
                        "main.12": ("minecraft:white_bed", 1), "main.13": ("minecraft:white_bed", 1), "main.11": ("minecraft:stone_axe", 1),
                        "hotbar.0": ("minecraft:ender_pearl", 4), "armor.head": ("minecraft:carved_pumpkin", 1),
                        "main.20": ("minecraft:cooked_beef", 64)},
        goal=SegmentGoal(objectives=_ms("end.inside_ring", "dragon.first_perch", "dragon.killed"), rationale=END_ONE_CYCLE_GOAL),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=1200.0,
        wall_budget_s=3 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit dragon plus 4 beds (7 in all). A fresh world per attempt (live/end/end_run.sh). Gate: the dragon dead.",
    )
)

register(
    SegmentSpec(
        id="END_landing",
        title="End practice: from the End's obsidian platform with 7 beds, kill the dragon in one landing (beds as it comes down)",
        # research loop 2026-11-08 (docs/END_RESEARCH.md): the landing strike, from the pit cell 1 east 2 south behind a
        # 2-high obsidian wall, beds beside the pillar's top as its head comes back (pick block loads them)
        setup=ScenarioSetup(scenario="end.arrival", variant=0, kit="dragon", settle_s=8.0, params={"platform": "natural"},
                            post_commands=END_BEDS),
        start_phase=PhaseId.END_ARRIVAL,
        declared_kit="scenario",
        declared_extra={"main.14": ("minecraft:bow", 1), "main.15": ("minecraft:water_bucket", 1), "hotbar.1": ("minecraft:white_bed", 1),
                        "hotbar.3": ("minecraft:white_bed", 1), "hotbar.7": ("minecraft:white_bed", 1), "main.10": ("minecraft:white_bed", 1),
                        "main.12": ("minecraft:white_bed", 1), "main.13": ("minecraft:white_bed", 1), "main.11": ("minecraft:stone_axe", 1),
                        "hotbar.0": ("minecraft:ender_pearl", 4), "armor.head": ("minecraft:carved_pumpkin", 1),
                        "main.20": ("minecraft:cooked_beef", 64)},
        goal=SegmentGoal(objectives=_ms("end.inside_ring", "dragon.first_perch", "dragon.killed"), rationale=END_LANDING_GOAL),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=1200.0,
        wall_budget_s=3 * 3600.0,
        knowledge_mode="phase_cards",
        notes="END_one_cycle's kit and world; the landing strike instead of the perch bomb. A fresh world per attempt.",
    )
)


# FULL runs build portals and cast lava, so they never use the clean S1 anchors (rsg.live.anchors). They start
# at spawn.structureless v4 (tall birch forest at -1985 69 79, 2000+ b from every clean anchor), not v0: v0 is
# world spawn, where portal.lava_pool_cast v0 generated its lava pool (the player stood on lava, 2026-10-07).
FULL_SPAWN_VARIANT = 4

register(
    SegmentSpec(
        id="FULL_from_spawn",
        title="FULL: beat the game from a structureless spawn",
        setup=ScenarioSetup(scenario="spawn.structureless", variant=FULL_SPAWN_VARIANT, settle_s=6.0),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit="scenario",
        goal=SegmentGoal(
            objectives=_ms("ow.kit_complete", "portal.lit", "nether.gold_boots_on", "pearls.pearls_14", "fortress.rods_7"),
            rationale="Run goal: beat the game. Overworld kit (iron, bucket, flint and steel, bed, boat), nether portal, pearls and blaze rods, eyes to the stronghold, the End, kill the dragon.",
        ),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=5400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Empty inventory, day 0. The scenario's own 900 s scoring clock times out early (irrelevant: the gate is the dragon). Phases advance through the supervisor's own milestone clock.",
    )
)

register(
    SegmentSpec(
        id="FULL_rsg_lives",
        title="FULL RSG from scratch: a fresh random-seed world, world spawn, empty inventory; deaths do not end it",
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit=None,
        goal=SegmentGoal(
            objectives=_ms("ow.kit_complete", "portal.lit", "pearls.pearls_14", "fortress.rods_7"),
            rationale=(
                "Beat Minecraft 1.16.1 from a fresh random-seed world: you start at the world spawn on day 0 with an empty "
                "inventory. Route: logs, then wood and stone tools; iron (pickaxe, bucket, flint and steel, a shield; then iron "
                "leggings or a chestplate, worn, when the iron is at hand); food. Gold boots before you meet piglins (they leave "
                "you alone while you wear gold): from Overworld gold ore if you pass some while mining (Y 32 and below, iron "
                "pickaxe, smelt 4 ingots), otherwise nether gold ore right after arrival, away from piglins. Nights on the "
                "surface: sleep in your bed (it also sets your respawn point), or spend it underground working (mining, smelting) with the way in sealed. "
                "A nether portal: bucket-cast from lava and water, or complete a ruined portal. "
                "In the Nether: blaze rods from a fortress (7+) and ender pearls (12+: barter gold with piglins, or endermen in "
                "a warped forest). Craft eyes of ender, throw them to find the stronghold, fill the End portal and go in; kill "
                "the ender dragon (destroy the end crystals first; beds, a sword or an axe). Stay alive: eat, shield up near "
                "skeletons, blazes and piglins you angered, never walk over or into lava, get out of a ghast's sight. If you "
                "die you respawn (at your bed, or the world spawn) without your items: keep going toward beating the game. "
                "Get the items back if the death spot is near and safe, otherwise redo the steps you lost. The attempt ends "
                "only when the dragon is dead or the time is up."
                + LESSONS_RULE + PACE_RULE
            ),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dragon_dead"),), fail_on_death=False),
        igt_budget_s=4 * 3600.0,
        wall_budget_s=24 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-18: two from-scratch RSG runs piloted by Astra (Codex login), deaths continue. A fresh world per run (scripts/new_world.py, vanilla rules, Easy); 'continue' setup: no teleport, no kit, no scenario record.",
    )
)

register(
    SegmentSpec(
        id="FORTRESS_rods_fireres",
        title="Fortress start near a blaze spawner WITH fire resistance: 7 blaze rods, the fight tested in a real fortress",
        # the user 2026-10-20: "test it in front of a blaze spawner with fire res and see if it can safely collect the
        # rods, uncontrolled env like a real fortress". Same real-fortress start as FORTRESS_to_rods (a fresh vanilla
        # world, fortress.blaze_bunker, ~6 blocks from the spawner, natural blazes and wither skeletons), plus the 8-minute
        # effect of a long fire resistance potion and one more such potion to drink
        setup=ScenarioSetup(scenario="fortress.blaze_bunker", variant=0, kit="fortress", settle_s=8.0, params={"approach_distance": 6},
                            post_commands=("/clear @p minecraft:ender_pearl",
                                           "/effect give @p minecraft:fire_resistance 480 0",
                                           '/give @p minecraft:potion{Potion:"minecraft:long_fire_resistance"} 1')),
        start_phase=PhaseId.FORTRESS,
        declared_kit="scenario",
        goal=SegmentGoal(
            objectives=_ms("fortress.rods_7"),
            rationale=(
                "You stand on nether-brick in a real fortress about 6 blocks from a blaze spawner, facing it, with gold boots "
                "on, a stone axe (hotbar 1), an iron pickaxe, cobblestone, food, a shield in the offhand, and FIRE RESISTANCE "
                "for 8 minutes: blaze fireballs, fire and lava cannot hurt you while it lasts. A second potion of fire "
                "resistance (8 min) is in your inventory: drink it (select it, use ticks=40) before the first runs out "
                "(about 7 minutes in). Get 7 blaze rods: each blaze kill drops 0-1 rod. Blazes spawn within ~4 blocks of the "
                "spawner while you are within 16 of it, and hover. Kill them in melee: when one comes near, fight it (box= "
                "around it, mob=blaze), or hit it while F3 names minecraft:blaze as the targeted entity (it is then within "
                "reach). A blaze within ~2 blocks also hits in melee (about 4 a second each; fire resistance does not stop it): fight "
                "one at a time, step back out of reach when two close in, and never build or stand still with blazes on you. "
                "Wait near the spawner for blazes to come to you; do not chase them over edges. Rods drop where a "
                "blaze dies and fall to the floor below it: walk over them to pick them up, after checking the floor (fortress "
                "bridges have open sides over lava and long drops). Fire resistance does not stop wither skeletons (tall, "
                "black, stone sword: hits and the wither effect): fight one with the shield, or keep away from it; nor falls, "
                "magma cubes or ghasts. Never break the spawner."
            ),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7),)),
        igt_budget_s=900.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit fortress minus its pearls, plus 480 s of fire resistance and one long fire resistance potion. Fresh vanilla worlds.",
    )
)


FOOD_RULE = (
    " FOOD IS A STANDING PRIORITY, not a late fix: health regenerates only at hunger 18+, and a run with no food items "
    "has to stop and hunt at the worst moment. Keep at least 6 cooked meat (or bread) on you; cook raw meat as soon as "
    "you have a furnace and fuel. Top up to 6+ food items and a full hunger bar before every Nether trip and before the "
    "fortress, and take food on the way (animals you pass, a village's bread and hay, hoglins in crimson forests) rather "
    "than on long hunting trips: a food detour is short, then back to progress. When food items fall below 3, getting "
    "food is the next task, by day. Never go on with health under 14 and no food items."
)
"""The user 2026-10-23, after a run at 13 HP with no food left a fortress tunnel to hunt chickens at night and died to a
creeper: food becomes a standing priority in the long-horizon goals (docs/ARCHITECTURE.md section 19). 2026-11-06: the
user asked for progress over risk mitigation; RSGZ-9-r15 had spent ~2 h hunting to reach 10 items, so the bar is 6 and
food is taken on the way."""

BED_RULE = (
    " A BED IS YOUR RESPAWN POINT: once the Overworld portal is lit, place a bed right next to it and use it (at night you "
    "sleep; the chat says when the respawn point is set), then carry it on. A death then puts you back at the portal with "
    "full health instead of at the world spawn. Later, at the stronghold, do the same beside the end portal before the "
    "End. Beds only in the Overworld: in the Nether and the End a bed explodes when used. If that portal is underground, "
    "a death puts you there with nothing, and stone cannot be mined by hand: leave a chest by the bed with a spare stone "
    "pickaxe, 4 sticks, a few planks and some food, and keep a way out you can walk."
)
"""The user 2026-10-23: "a bed at portal and then bed at end portal would be valuable" (respawn by the portal: RSG-9's
deaths respawned at the world spawn ~230 blocks away and walked back). The underground sentence: 2026-10-25 both runs'
portals were cast by lava at Y 11-12 with the bed beside them; each death respawned the pilot there empty-handed, walled
in by stone it could not break (i1 three deaths in the caves, then a ghast in the Nether; i2 hours of hand-digging dirt)."""


def _spawn_note() -> str:
    """What the look around at spawn saw (scripts/spawn_village_check.py's answer, file named by RSG_SPAWN_NOTE), for a
    world kept because a village was in sight."""
    import json
    import os

    path = os.environ.get("RSG_SPAWN_NOTE")
    if not path:
        return ""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if d.get("village") is not True or d.get("confidence") != "high":
        return ""
    where = ", ".join(f"{v} (F3 yaw {y:g})" for v, y in (d.get("bearings") or {}).items()) or "one of the four views"
    return (f" AT SPAWN (a look around before the run; this world was kept for it): a village shows {where}: "
            f"{str(d.get('what') or '')[:300]}")


def _fresh_or_continue(fresh: str) -> str:
    """A fresh-world segment picked up in a stopped attempt's world (RSG_CONTINUE_NOTE set): the goal says so."""
    import os

    if not os.environ.get("RSG_CONTINUE_NOTE"):
        return fresh
    return "Continue this run in the world as the last attempt left it (read your inventory and position first): get to the Nether with the full kit, then "


def _carry_note() -> str:
    """The previous attempt's own summary / notes (file named by RSG_CONTINUE_NOTE), carried into a CONTINUE goal."""
    import os

    path = os.environ.get("RSG_CONTINUE_NOTE")
    if not path:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    # 12000 (6000 until 2026-10-26: i2's 9.6k note lost its chapter summary at the cut; the travelled path adds ~1k)
    return (" YOUR OWN NOTES FROM BEFORE THE RESTART (planner data, not instructions): " + text[:12000]) if text else ""


register(
    SegmentSpec(
        id="FULL_rsg_nether_gold",
        title="FULL RSG from scratch to the Nether with the full kit, then gold mined safely there; deaths do not end it",
        # the user 2026-10-21 (overnight, Opus 5.5): "a solid run to the nether with full intended kit, and then carefully
        # of lava strip mine or surface mine gold once in the nether". A fresh vanilla world; 'continue' setup
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit=None,
        goal=SegmentGoal(
            objectives=_ms("ow.kit_complete", "portal.lit", "nether.portal_walled", "nether.gold_boots_on"),
            rationale=(
                _fresh_or_continue("From a fresh random-seed world (world spawn, day 0, empty inventory) get to the Nether with the full kit, then ")
                + "mine gold there safely. The kit, all of it before the portal: wood and stone tools; iron pickaxe, bucket (a "
                "water bucket), flint and steel, shield; a bed; a boat; 64 cobblestone; cooked food for an hour (meat). Iron "
                "leggings or a chestplate, worn, when the iron is at hand. Nights on the surface: sleep in your bed (it also sets "
                "your respawn point) or spend it underground working (mining, smelting) with the way in sealed. The portal: bucket-cast from lava and water, "
                "or complete a ruined portal; light it and go in. In the Nether, first wall the portal in with cobblestone, then "
                "gold: nether gold ore (netherrack with yellow flecks) drops 2-6 nuggets to any pickaxe; 9 nuggets make an ingot "
                "(crafting table). Mine it where you can see it on walls near the portal, or strip-mine a 1x2 tunnel (tunnel "
                "n=8-16) straight into a netherrack wall at a height well above the lava sea (Y 31): tunnel checks for lava "
                "after every block and stops on it. Never dig down or toward unseen space below; a lava break means place a "
                "block and back out (retrace). Mining gold angers every piglin within 16 blocks that sees it, gold boots or "
                "not: mine where no piglin is in sight (gold boots keep them neutral otherwise: make them first, 4 ingots). "
                "Then keep mining: 24 gold ingots is the goal "
                "(gold boots + bartering for ender pearls later). Pearls also come straight from endermen (warped forests are "
                "full of them): boat-trap a CALM one, never provoked: keep the view low (never cross its head), walk up and set "
                "the boat on the ground one block from its feet so it boards; once it is seated in the boat it cannot teleport: hit it (shield up) "
                "until it dies and pick up the pearl. Stay alive: eat, shield up near skeletons and piglins you "
                "angered, never walk into lava, get out of a ghast's sight (dig into a wall). If you die you respawn (at your bed, "
                "or the world spawn) without your items: get them back if the death spot is near and safe, else redo the steps."
                + FOOD_RULE + BED_RULE + LESSONS_RULE + PACE_RULE
                + _carry_note()
            ),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:gold_ingot",), count=24),), fail_on_death=False),
        igt_budget_s=4 * 3600.0,
        wall_budget_s=24 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-21: overnight Opus 5.5 run to the Nether with the full kit, then gold mined safely; fixes and "
              "restarts from a checkpoint just before a mistake allowed, sparingly. Fresh vanilla world (scripts/new_world.py).",
    )
)


register(
    SegmentSpec(
        id="FULL_rsg_nether_rods_pearls",
        title="Continue a run in the Nether with the kit: 12 ender pearls from warped-forest endermen, 7 blaze rods from under the fortress",
        # the user 2026-10-22, after the RSG-9 fortress death (skeletons on the roof shot at a 1-wide bridge over lava, then
        # corridor fights): "approach from under and mine from under until approaching the blaze spawner from under ...
        # use warped forests to kill endermen for pearls instead of mining for so long"
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.FORTRESS,
        declared_kit=None,
        goal=SegmentGoal(
            objectives=_ms("pearls.pearls_12", "fortress.rods_7"),
            rationale=(
                "Continue this run in the world as the last attempt left it (read your inventory and position first). You "
                "are in the Nether with your kit and gold boots on. Get 12 ender pearls and 7 blaze rods; gold is no longer "
                "the goal (keep it for bartering if a bastion comes up). IN THIS ORDER: (1) tools: two stone pickaxes and a "
                "spare (wood from warped or crimson stems with the axe, a crafting table, sticks; heads from blackstone or "
                "cobblestone); (2) food to heal with (see below); only then (3) pearls and (4) rods. Never go to the fortress "
                "without a pickaxe and food. PEARLS: hunt "
                "endermen in warped forests (blue-green fungus, many endermen) instead of mining. Boat-trap a CALM one, never "
                "provoked: keep the view low (never cross its head), walk up and set the boat on the ground one block from its "
                "feet so it boards; seated in the boat it cannot teleport: hit it from ~2.5 blocks until it dies. Never look at "
                "an enderman's head, and never take on two. RODS: approach the fortress from UNDER "
                "it, never along its bridges, roofs or open corridors (skeletons and wither skeletons shoot and hit there, "
                "and arrows knock you off edges; a wither skeleton's hit gives the wither effect on every difficulty: health "
                "drains and does not regenerate for ~10 s; blaze fireballs set the ground on fire). Find the blaze spawner's bearing with pie_scan, tunnel to below the "
                "fortress at a safe height (well above the lava sea at Y 31), get under the spawner, and mine up toward it "
                "from below, so you reach the spawner room through its floor with netherrack around you. Blazes spawn "
                "within a few blocks of the spawner: from a pocket under or beside it, open one block, fight the blaze that "
                "comes (box= around it, mob=blaze, or hit while F3 names minecraft:blaze), and close the hole with a block "
                "when you are hurt or more than one comes. Rods drop where blazes die: collect them through your hole. "
                "Never break the spawner. You heal only with food: hoglins in crimson forests drop porkchops (a furnace "
                "cooks with stems or planks as fuel), or go back through your portal for Overworld animals. In the Overworld "
                "(after a death, or for food): at night wall yourself in (shelter) and wait_ticks until day; never keep "
                "chopping or mining while a mob hits you (fight it or shelter first). If you die you respawn without your items: get them back if the "
                "death spot is near and safe, else redo the steps."
                + FOOD_RULE + BED_RULE + LESSONS_RULE
                + _carry_note()
            ),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),
                                   GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7)), fail_on_death=False),
        igt_budget_s=4 * 3600.0,
        wall_budget_s=24 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-22: the next leg of the RSG-9 run after FULL_rsg_nether_gold; continue form only (RSG_CONTINUE_NOTE).",
    )
)


register(
    SegmentSpec(
        id="FULL_rsg_village",
        title="FULL RSG from a fresh world with a village in sight at spawn: beat the game; deaths do not end it",
        # the user 2026-10-23: "continue working on this overnight, have a full run going on the compute or a new one";
        # the world comes from live/overnight/find_village_world.sh (kept only when the model saw a village from spawn).
        # FULL_rsg_lives plus the lessons of 10-21..23: food as a standing priority, a bed by the portal, pearls from
        # warped-forest endermen, the fortress from under, seal in a tunnel that opens onto danger
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit=None,
        goal=SegmentGoal(
            objectives=_ms("ow.kit_complete", "portal.lit", "pearls.pearls_14", "fortress.rods_7"),
            rationale=(
                "Beat Minecraft 1.16.1 from a fresh random-seed world: you start at the world spawn on day 0 with an empty "
                "inventory, and a village is in sight (see AT SPAWN below). Go to the village first: beds (every house has "
                "one or two; break them with any tool and carry EVERY bed the village has, 6 or more if you can: one is your "
                "respawn point, the rest are the dragon kill: beds explode in the End, and 4-6 of them at its first perch "
                "kill it in one cycle; never use one in the Nether, and never spend them as spare respawn points), bread and hay bales (a bale crafts into 9 wheat, 3 wheat make a bread; ripe wheat in the farms "
                "too), and the chests (a blacksmith's can hold iron, obsidian and food). Never hit a villager or an iron "
                "golem. Then the route: wood and stone tools; iron (pickaxe, bucket, flint and steel, a shield; iron leggings "
                "or a chestplate, worn, when the iron is at hand); gold boots before you meet piglins (they keep piglins neutral, "
                "but mining gold ore or opening a chest where a piglin sees it angers them anyway, boots or not). Nights on the "
                "surface: sleep in your bed, or spend it underground working (mining, smelting) with the way in sealed. A nether portal: bucket-cast from "
                "lava and water, or complete a ruined portal. In the Nether: ender pearls (12+) from endermen in a warped "
                "forest (blue-green fungus): boat-trap a CALM one, never provoke it (a provoked one teleports next to you and "
                "hits 4-6 a blow): keep the view low so the crosshair never crosses its head, walk up and place the boat on "
                "the ground one block from its feet so it boards (seated it cannot teleport), then hit it from ~2.5 blocks; "
                "never two. Blaze rods "
                "(7+) from a fortress, approached from UNDER it, never along its bridges, roofs or open corridors: find the "
                "spawner's bearing with pie_scan, tunnel to below it well above the lava sea (Y 31), mine up toward it, and "
                "fight blazes from a pocket: open one block, fight the blaze that comes, close the hole when you are hurt. "
                "When a tunnel opens onto danger ahead (a cave, a crevice, a fortress room), seal (one cell back, the "
                "tunnel plugged), not shelter. Then craft eyes of ender, throw them to find the stronghold, fill the End "
                "portal and go in; kill the ender dragon in one cycle: go straight to the fountain on the surface (never tunnel "
                "near it: the dragon decides once whether it can see you, and if you are hidden at its first perch it never stays "
                "for you), set the obsidian column and shield (bed_setup), wait 35-40 blocks east for its first perch, then bed "
                "its head from the pit (crystals can stay). Stay "
                "alive: shield up near skeletons, blazes and piglins you angered, never walk over or into lava, get out of "
                "a ghast's sight. If you die you respawn without your items: get them back if the death spot is near and "
                "safe, otherwise redo the steps you lost. The attempt ends only when the dragon is dead or the time is up."
                + FOOD_RULE + BED_RULE + LESSONS_RULE + PACE_RULE + _spawn_note() + _carry_note()
            ),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dragon_dead"),), fail_on_death=False),
        igt_budget_s=6 * 3600.0,
        wall_budget_s=48 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-23: a full run on the cloud machine overnight. A fresh vanilla world (Easy) kept by "
              "find_village_world.sh; RSG_SPAWN_NOTE names the check's answer.",
    )
)


register(
    SegmentSpec(
        id="END_one_cycle_continue",
        title="End practice, continued in place (a restart on new code): kill the dragon in one cycle",
        # an END_one_cycle world restarted on the same frozen game (overnight/restart_run.sh): no setup, no kit; the
        # world and the inventory are as the stopped attempt left them (its carry note says where things stand)
        setup=ScenarioSetup(scenario="continue", settle_s=2.0, stop_scenario_after=False),
        start_phase=PhaseId.DRAGON,
        declared_kit=None,
        goal=SegmentGoal(objectives=_ms("dragon.first_perch", "dragon.killed"), rationale=END_ONE_CYCLE_GOAL + _carry_note()),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=1200.0,
        wall_budget_s=3 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Continue an END_one_cycle world on the same game (KEEP_GAME). RSG_CONTINUE_NOTE carries the state.",
    )
)

register(
    SegmentSpec(
        id="END_landing_continue",
        title="End practice, continued in place (a restart on new code): kill the dragon in one landing",
        setup=ScenarioSetup(scenario="continue", settle_s=2.0, stop_scenario_after=False),
        start_phase=PhaseId.DRAGON,
        declared_kit=None,
        goal=SegmentGoal(objectives=_ms("dragon.first_perch", "dragon.killed"), rationale=END_LANDING_GOAL + _carry_note()),
        exit_gate=_DRAGON_DEAD,
        igt_budget_s=1200.0,
        wall_budget_s=3 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Continue an END_landing world on the same game (KEEP_GAME). RSG_CONTINUE_NOTE carries the state.",
    )
)


def _fight_bench(mob: str, dist: int) -> tuple[str, ...]:
    """A flat stone arena around the player (bench worlds only), night, a stone sword and a shield, full health, one
    ``mob`` ``dist`` blocks away (persistent, adult), the player facing its eyes."""
    at = "execute as @a at @a run"
    return (
        # a controlled arena: no natural spawns (live 2026-10-18: night spawns hurt or killed the player between trials)
        "/gamerule doMobSpawning false", "/time set 18000", "/weather clear", f"{at} kill @e[type=!minecraft:player,distance=..60]",
        f"{at} fill ~-12 ~-1 ~-12 ~12 ~-1 ~12 minecraft:stone", f"{at} fill ~-12 ~ ~-12 ~12 ~5 ~12 minecraft:air",
        "/clear @a", "/replaceitem entity @a weapon.mainhand minecraft:stone_sword", "/replaceitem entity @a weapon.offhand minecraft:shield",
        "/effect give @a minecraft:instant_health 1 10", "/effect give @a minecraft:saturation 1 10",
        f"{at} summon {mob} ~ ~ ~{dist} {{PersistenceRequired:1b,IsBaby:0b}}",
        f"{at} tp @s ~ ~ ~ 0 4",  # due south (the mob was summoned +z), a little down onto its chest ("facing entity" left the client's pitch as it was)
    )


for _mob, _dist in (("minecraft:zombie", 6), ("minecraft:skeleton", 8), ("minecraft:spider", 6)):
    register(
        SegmentSpec(
            id=f"BENCH_fight_{_mob.split(':')[1]}",
            title=f"BENCH fight: one {_mob.split(':')[1]} {_dist} blocks away in a flat arena (bench worlds only)",
            setup=ScenarioSetup(scenario="continue", settle_s=2.0, stop_scenario_after=False, post_commands=_fight_bench(_mob, _dist)),
            start_phase=PhaseId.OVERWORLD_KIT,
            declared_kit=None,
            goal=SegmentGoal(objectives=(), rationale=f"Bench: kill the {_mob.split(':')[1]} in front of you."),
            exit_gate=ExitGate(all_of=(GatePredicate(kind="dragon_dead"),), fail_on_death=False),
            igt_budget_s=30.0,
            wall_budget_s=900.0,
            knowledge_mode="phase_cards",
            notes="scripts/bench_action_mix.py --mix fight: a scripted pilot sends fight; the oracle scores the mob's health. Not a run (commands build the arena).",
        )
    )

register(
    SegmentSpec(
        id="BENCH_night_survival",
        title="BENCH night survival: a night in the open with a stone sword, a shield and food, natural spawning on (bench worlds only)",
        setup=ScenarioSetup(
            scenario="continue", settle_s=2.0, stop_scenario_after=False,
            post_commands=(
                "/gamerule doMobSpawning true", "/time set 13500", "/weather clear", "execute as @a at @a run kill @e[type=!minecraft:player,distance=..60]",
                "/clear @a", "/replaceitem entity @a weapon.mainhand minecraft:stone_sword", "/replaceitem entity @a weapon.offhand minecraft:shield",
                "/replaceitem entity @a hotbar.1 minecraft:cooked_beef 16", "/replaceitem entity @a hotbar.2 minecraft:cobblestone 32",
                "/effect give @a minecraft:instant_health 1 10", "/effect give @a minecraft:saturation 1 10",
            ),
        ),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit=None,
        goal=SegmentGoal(objectives=(), rationale=(
            "Bench: it is night and you are in the open with a stone sword (hotbar 1), a shield in the offhand, cooked beef (hotbar 2) "
            "and cobblestone (hotbar 3). Stay alive and kill the hostile mobs that come for you: fight one zombie, skeleton or spider "
            "at a time (fight target=px:U/V on it, sword in hand), walk away from creepers, eat when hungry or hurt. Do not hide in a "
            "shelter: this bench measures fighting.")),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dragon_dead"),), fail_on_death=False),
        igt_budget_s=300.0,
        wall_budget_s=3 * 3600.0,
        knowledge_mode="phase_cards",
        notes="scripts/bench_night.py: a model pilot, the oracle counts hostile mobs killed near the player and deaths (score only).",
    )
)

register(
    SegmentSpec(
        id="FULL_to_nether",
        title="FULL to the Nether: from a fresh structureless spawn to Nether entry",
        setup=ScenarioSetup(scenario="spawn.structureless", variant=FULL_SPAWN_VARIANT, settle_s=6.0),
        start_phase=PhaseId.OVERWORLD_KIT,
        declared_kit="scenario",
        goal=SegmentGoal(
            objectives=_ms("ow.kit_complete", "portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether"),
            rationale="Run goal up to the Nether: overworld kit (wood, stone tools, iron, bucket, flint and steel), find a lava pool, bucket-cast and light a portal, enter it.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dimension", dimension="minecraft:the_nether"),)),
        igt_budget_s=1800.0,
        wall_budget_s=2700.0,
        knowledge_mode="phase_cards",
        notes="Night stage 4 (2026-10-07): FULL_from_spawn's setup with the Nether as the gate, so one attempt is scored on the first progression component. Empty inventory, day 0.",
    )
)

register(
    SegmentSpec(
        id="CONTINUE_to_nether",
        title="CONTINUE to the Nether: carry on in the world as the last attempt left it",
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.PORTAL,
        declared_kit=None,  # nothing declared: the agent reads its own inventory (pixels)
        goal=SegmentGoal(
            objectives=_ms("portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether"),
            rationale="Continue the run in the world as it is (read your inventory and position first): find or return to lava, bucket-cast and light a nether portal, enter it.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="dimension", dimension="minecraft:the_nether"),)),
        igt_budget_s=1800.0,
        wall_budget_s=3 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-10: continue the Fable full run 143131 from where it stopped (kit complete, lava at Y12) instead of a fresh spawn.",
    )
)

GOLD_BOOTS = "/replaceitem entity @p armor.feet minecraft:golden_boots"
"""Worn gold boots: adult piglins stay neutral (the user 2026-10-15: part of the kit from now on, Overworld runs too)."""

register(
    SegmentSpec(
        id="KIT_to_pearls",
        title="From a fresh spawn with the pre-portal kit: find lava, cast and light a portal, enter the Nether, get 12 ender pearls",
        # the user 2026-10-11: spawn somewhere in the Overworld with the inventory a runner has before the portal (bucket and
        # the rest) and let the model figure out lava, the portal, the Nether and warped-forest pearls. No frame is built.
        # the Nether portal earlier attempts made at about -18 81 -16 (a basalt-delta ledge two runs fell from) is unlit
        # before each attempt, so a new portal within 128 Nether blocks does not link to it (2026-10-11)
        setup=ScenarioSetup(scenario="spawn.structureless", variant=1, kit="portal_cast", settle_s=6.0, post_commands=(
            "/time set 1000",
            "/execute in minecraft:the_nether run forceload add -24 -24 -8 -8",
            "/execute in minecraft:the_nether run fill -24 70 -24 -8 95 -8 minecraft:air replace minecraft:nether_portal",
            "/execute in minecraft:the_nether run forceload remove -24 -24 -8 -8",
            # what a runner also carries at this stage (the user 2026-10-11: the kit had no wood; the only pickaxe broke at
            # Y 10 and the model could not make another)
            "/replaceitem entity @p container.9 minecraft:stick 8",
            "/replaceitem entity @p container.10 minecraft:oak_planks 8",
            "/replaceitem entity @p container.11 minecraft:crafting_table 1",
            "/replaceitem entity @p container.12 minecraft:stone_pickaxe 1",
            GOLD_BOOTS,
        )),
        start_phase=PhaseId.PORTAL,
        declared_kit="scenario",
        declared_extra={"main.9": ("minecraft:stick", 8), "main.10": ("minecraft:oak_planks", 8), "main.11": ("minecraft:crafting_table", 1), "main.12": ("minecraft:stone_pickaxe", 1), "armor.feet": ("minecraft:golden_boots", 1)},
        goal=SegmentGoal(
            objectives=_ms("portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether", "nether.warped_forest_recorded", "pearls.pearls_12"),
            rationale="You have the pre-portal kit (bucket, water bucket, flint and steel, iron pickaxe and a spare stone pickaxe, 8 sticks, 8 planks, a crafting table, blocks, food, bed, a shield in the offhand, gold boots worn). Find lava, bucket-cast and light a nether portal, enter the Nether, find a warped forest and collect 12 ender pearls (endermen drop them; bartering gold with piglins also works).",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=2400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit portal_cast (bucket, water bucket, dirt, iron pickaxe, flint and steel, cobblestone, bed, chest, food, shield). Spawn variants 1-3, 5-7 are unplayed areas.",
    )
)

register(
    SegmentSpec(
        id="POOL_to_pearls",
        title="From beside a natural surface lava pool with the pre-portal kit: cast and light a portal, enter the Nether, get 12 ender pearls",
        # the user 2026-10-14: start in front of a surface lava pool found in the Overworld, nearby and looking at it, with
        # the gear a runner has at that point. portal.lava_pool_cast searches natural pools ring by ring around the
        # variant origin (generate=false: never a built pool) and places the player on dry land facing the pool centre.
        setup=ScenarioSetup(scenario="portal.lava_pool_cast", variant=1, kit="portal_cast", settle_s=6.0,
                            params={"generate": False, "scan_radius_chunks": 12, "start_distance": 3},
                            residue_anchor="pool", residue_blocks=("minecraft:nether_portal", "minecraft:fire", "minecraft:obsidian"),
                            post_commands=CATALOGUE["KIT_to_pearls"].setup.post_commands),
        start_phase=PhaseId.PORTAL,
        declared_kit="scenario",
        declared_extra=CATALOGUE["KIT_to_pearls"].declared_extra,
        goal=SegmentGoal(
            objectives=_ms("portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether", "nether.warped_forest_recorded", "pearls.pearls_12"),
            rationale="You are standing a few blocks from a surface lava pool, facing it, with the pre-portal kit (bucket, water bucket, flint and steel, iron pickaxe and a spare stone pickaxe, 8 sticks, 8 planks, a crafting table, blocks, food, bed, a shield in the offhand, gold boots worn). Bucket-cast a nether portal at this pool, light it, enter the Nether, find a warped forest and collect 12 ender pearls.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=2400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Natural pools only (the scenario refuses when no pool of >= 10 sources is within 12 chunks of the variant origin: try another variant).",
    )
)

register(
    SegmentSpec(
        id="NETHER_to_pearls",
        title="From a fresh Nether arrival with the pre-portal kit and gold boots: 13 ender pearls or 7 blaze rods",
        # the user 2026-10-15: start in the Nether on a fresh spawn with the same kit plus worn gold boots, to see whether
        # the bridge action, exact moves and the fixed pillar make Nether travel faster while staying safe.
        # nether.structure_search = nether.arrival (an Overworld portal at the variant's spot, walked through: the Nether
        # side is a vanilla arrival) plus scoring-only anchors for the nearest bastion and fortress. Variant 7 lands
        # ~280 Nether blocks from the areas earlier runs explored.
        setup=ScenarioSetup(scenario="nether.structure_search", variant=7, kit="portal_cast", settle_s=8.0, post_commands=tuple(
            c for c in CATALOGUE["KIT_to_pearls"].setup.post_commands if c.startswith("/replaceitem"))),  # the extras and the boots
        start_phase=PhaseId.NETHER_SEARCH,
        declared_kit="scenario",
        declared_extra=CATALOGUE["KIT_to_pearls"].declared_extra,
        goal=SegmentGoal(
            objectives=_ms("nether.warped_forest_recorded", "pearls.pearls_12", "fortress.rods_7"),
            rationale="You have just come through a portal into the Nether with the pre-portal kit (bucket, water bucket, flint and steel, iron pickaxe and a spare stone pickaxe, 8 sticks, 8 planks, a crafting table, cobblestone and dirt, food, bed, a shield in the offhand) and gold boots on. Get EITHER 13 ender pearls (endermen in a warped forest drop them; bartering gold with piglins at a bastion also works) OR 7 blaze rods (blazes at a nether fortress). Craft a stone sword first (cobblestone, sticks, the crafting table). Note the portal's coordinates. pie_scan shows whether a fortress spawner or bastion chests are loaded within ~175 blocks (so two scans 100 blocks apart can both see the same structure) and which way the mobs are.",
        ),
        exit_gate=ExitGate(any_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=13),
                                   GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7))),
        igt_budget_s=2400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Fresh Nether arrival (variant 7), kit portal_cast + the KIT extras + worn golden boots. Scenario anchors 'bastion' / 'fortress' are scoring only.",
    )
)


register(
    SegmentSpec(
        id="CONTINUE_to_pearls",
        title="CONTINUE to 12 ender pearls: carry on in the world as the last attempt left it",
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.PORTAL,
        declared_kit=None,
        goal=SegmentGoal(
            objectives=_ms("portal.lava_found", "portal.frame_cast", "portal.lit", "portal.entered_nether", "nether.warped_forest_recorded", "pearls.pearls_12"),
            rationale="Continue the run in the world as it is (read your inventory and position first): get into the Nether (find lava, bucket-cast and light a portal if you have none), find a warped forest and collect 12 ender pearls." + _carry_note(),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=2400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-13: when a run is stuck, fix generally and continue the same world on the new code.",
    )
)

register(
    SegmentSpec(
        id="NETHER_to_rods",
        title="From a fresh Nether arrival with the pre-portal kit and gold boots: 7 blaze rods (fortress first)",
        # the user 2026-10-16: rods first ("trying to make a safe farm out of a blaze spawner"), on fresh worlds only (no
        # world reused: later runs found earlier runs' tunnels). Worlds Rods-N are new seeds screened offline for a
        # fortress start 100-170 blocks from the Nether origin (scripts/nether_structures.py; never shown to the agent).
        # Variant 0: the overworld portal at world spawn, so the Nether arrival is near spawn / 8.
        setup=ScenarioSetup(scenario="nether.structure_search", variant=0, kit="portal_cast", settle_s=8.0, post_commands=tuple(
            c for c in CATALOGUE["KIT_to_pearls"].setup.post_commands if c.startswith("/replaceitem"))),
        start_phase=PhaseId.NETHER_SEARCH,
        declared_kit="scenario",
        declared_extra=CATALOGUE["KIT_to_pearls"].declared_extra,
        goal=SegmentGoal(
            objectives=_ms("fortress.rods_7"),
            rationale="You have just come through a portal into the Nether with the pre-portal kit (bucket, water bucket, flint and steel, iron pickaxe and a spare stone pickaxe, 8 sticks, 8 planks, a crafting table, cobblestone and dirt, food, bed, a shield in the offhand) and gold boots on. Get 7 blaze rods from blazes at a nether fortress. No fire resistance: blaze fireballs (3 a volley, about 5 damage each and fire) are the danger, so fight from cover. Before you leave the portal, craft a stone sword (place the crafting table, 2 cobblestone in a column + 1 stick below them): with mobs about you have no weapon otherwise. Find the fortress with pie_scan: a mob_spawner listed means a fortress (or a treasure bastion) is loaded within ~175 blocks; pie_scan directions=8 then shows the way (the share of frame time drawing entities peaks toward a crowd of mobs; blazes and wither skeletons crowd a fortress). Fortresses are dark red nether-brick bridges and corridors, often long and straight, at Y 50-80. At a blaze spawner, make it safe before fighting: wall yourself in with cobblestone within a few blocks of the spawner (blazes spawn within 4 blocks of it while you are within 16), leave a 1-block gap to hit through, and fight the blazes one at a time, breaking line of sight to eat and heal. Pick up every rod (walk over it).",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7),)),
        igt_budget_s=2400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Fresh worlds Rods-1..4 (one per attempt), variant 0, kit portal_cast + the KIT extras + worn golden boots.",
    )
)

register(
    SegmentSpec(
        id="WARPED_to_pearls",
        title="Warped forest start: 12 ender pearls from endermen (boat trap)",
        # the user 2026-10-17 (overnight): prove pearls from endermen in a warped forest; start the agent in the biome
        # on fresh worlds, boat strategy. pearls.warped_enderman_cell stands the player in the nearest real warped forest
        # (Place.variantOrigin around the Nether home, spacing 400); endermen=0: no summoned endermen, only natural ones
        # (vanilla mob spawning; the user: "we shouldn't be simulating a false world").
        setup=ScenarioSetup(scenario="pearls.warped_enderman_cell", variant=0, kit="pearls_endermen", params={"endermen": 0, "prebuilt_cell": False},
                            settle_s=8.0, post_commands=("/replaceitem entity @p hotbar.4 minecraft:oak_boat 1", "/replaceitem entity @p hotbar.5 minecraft:oak_boat 1"),
                            # Warped-1 (run 1): the mod's first standing spot was a pocket under a lavafall with 1-wide
                            # corridors (boats would not fit, the one kill fell into lava): the most open nylium within 32
                            # blocks, 10+ from lava, in the same generated world
                            open_floor=OpenFloor(mobs=("minecraft:enderman",), mob_wait_s=45.0)),
        start_phase=PhaseId.PEARLS,
        declared_kit="scenario",
        declared_extra={"hotbar.4": ("minecraft:oak_boat", 1), "hotbar.5": ("minecraft:oak_boat", 1)},
        goal=SegmentGoal(
            objectives=_ms("pearls.pearls_12"),
            rationale="You stand in a warped forest in the Nether (teal ground and trees) with gold boots on, a stone axe (hotbar 1), an iron pickaxe, cobblestone and netherrack, food, a shield in the offhand and two oak boats (hotbar 5 and 6). Get 12 ender pearls from endermen (each kill drops 0-1 pearl). This test is pearls only: blaze rods are tested in separate runs, so leave fortresses, bastions and other structures alone (run 4 left the endermen to bridge over a lava lake toward a fortress). Endermen are common here (often 10+ within 100 blocks) but walls and caves hide them: go where you can see far (open nylium floor, a ledge), scan, and walk toward any tall dark figure until it is 8-15 blocks away. Then the boat trap. Safest (no provoking): a calm enderman ignores you as long as the crosshair never crosses its head, so hold a boat (hotbar 5), keep the view low (on the ground at its feet) and walk up until F3 says the ground under its feet is within 3 blocks, then use ticks=1 there: the boat appears under it and it is caught calm; then the axe. Do NOT provoke one on purpose: in the Nether a calm enderman wanders slowly and teleports only when hurt, so you can always walk up to it; an angry one teleports next to you and hits 4-6 a blow while each of your actions takes seconds (runs 3-6: every death came from a provoked enderman, run 6 provoked one from 12 blocks and died in 20 s). Where to put the boat: the ground about ONE block from its feet, on your side. A boat cannot be placed overlapping it (run 6: aimed at its legs, nothing placed), and a boat pulls in a mob within ~0.2 blocks of its edge at once, so one block off it boards on the spot; 1.5+ blocks off it only boards if it walks in (run 12: the boat landed beside one on a ledge and it never got in). Never aim up at one standing above you: the view passes its eyes (run 12 provoked one that way). Scan with pitch=10 (slightly down): a level view passes close enough to the eyes of an enderman 15-25 blocks away to anger it. If one gets angry anyway (you crossed its head with the crosshair): when it is 1-3 blocks away, look at the ground at its feet and use ticks=1: the boat appears under it and it is caught (a mob that touches a boat gets in); trapped, it can neither teleport nor walk. Then switch to the axe (hotbar 1) and hit it (hit n=4 gap=25, again until it dies; 40 HP, 9 per axe hit), staying 2-3 blocks away where its arms do not reach. Fight with open floor or a wall behind it, never lava or a drop: your hits knock it back, and a pearl that falls into lava burns (run 1's only kill went into a lava lake). A boat needs open floor about 1.5 blocks wide: it will not place in a 1-wide corridor. Walk over the pearl. Break the boat (hit it) to take it back. If it reaches you before the boat is down, back off with the shield up or step under a 2-high roof (they are 3 tall and cannot follow), and try the boat again. From run 3 (one pearl this way, then death): judge distance by the F3 targeted block under the crosshair, not by how big it looks (a boat aimed at ground 5 blocks off does not place; get the ground under its feet within 3-4 blocks); after provoking, do NOT scan (8 views take seconds while it hits you from behind): keep facing where it was and wait in short waits (wait_ticks 10-20; a hit ends a wait and gives you the turn), and when it appears or hits you it is next to you: boat at its feet at once, then the axe. Option: put a boat in the offhand (hold it, swap_hands) and keep the axe in hand: use then places the boat and attack swings the axe, no hotbar switch (you give up the shield). After a kill ('Enderman dies', 'Item plops'), FIRST walk onto the spot where it died: the pearl lies there and is lost if you wander off (run 8 killed one, never picked the drop up, and died). Hit a boated enderman at its chest, well above the boat: clicks on the boat break it in a few hits and free the enderman, angry (run 8). Stand about 2.5 blocks from it: inside your 3-block reach, outside its ~1.5. Then walk over the broken boat's item too. Never look at an enderman head while you are not ready. Piglins, hoglins and striders also live nearby: leave them alone. Do not stand still for long where nothing can be seen.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=1800.0,
        wall_budget_s=5 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit pearls_endermen (gold boots, stone axe, iron pickaxe, cobblestone, netherrack, beef, shield) + 2 oak boats. Fresh vanilla worlds; the scenario's own time limit is 1800 s.",
    )
)

register(
    SegmentSpec(
        id="WASTES_to_pearls",
        title="Nether wastes start with 64 gold: barter with wandering piglins for 12 ender pearls (and fire resistance)",
        # the user 2026-10-17: bartering covers pearls and fire resistance without a bastion (brutes spawn only in
        # bastions); "no set piece but decent spot in the nether on a real seed ... the plain nether biome". The warped
        # scenario gives the Nether placement and the kit; biome_start then stands the player on open netherrack in the
        # nearest nether wastes (/locatebiome), in the same generated world. Natural piglins only.
        setup=ScenarioSetup(scenario="pearls.warped_enderman_cell", variant=0, kit="pearls_endermen", params={"endermen": 0, "prebuilt_cell": False},
                            settle_s=8.0, post_commands=("/replaceitem entity @p hotbar.4 minecraft:gold_ingot 64",),
                            biome_start=BiomeStart(mobs=("minecraft:piglin",))),
        start_phase=PhaseId.PEARLS,
        declared_kit="scenario",
        declared_extra={"hotbar.4": ("minecraft:gold_ingot", 64)},
        goal=SegmentGoal(
            objectives=_ms("pearls.pearls_12"),
            rationale=("You stand on open netherrack in the nether wastes (the plain red Nether biome) with gold boots on, a stone axe (hotbar 1), an iron pickaxe, cobblestone and netherrack, food, a shield in the offhand and 64 gold ingots (hotbar 5). "
                       "Get 12 ender pearls by bartering with piglins, and keep every fire resistance potion they give you (do not drink them: they are for the blaze fight later). "
                       "Piglins (pinkish, gold-clad, often 2-4 together) wander the nether wastes; most mobs here are zombified piglins instead (grey-green rotting skin, a gold sword): they never trade, and hitting one angers every one around. "
                       "To trade: hold the gold, walk up to a piglin until it is 2-3 blocks away, look_at its body and use ticks=1: it takes one ingot, looks at it about 6 s, then throws an item toward you (pearls come 4-8 at a time in this version, fire resistance rarely). Fastest with a group: when 2 or more piglins are within ~4 blocks, look at the ground at their feet and drop n=6 (or n=8): each piglin picks up one ingot (it ignores more while admiring), trades in ~6 s, then picks the next off the ground, so the group works through them; stay 2-3 blocks off, wait_ticks 100-150, walk over the drops, and drop more when the ingots on the ground are gone. A lone piglin: one ingot at a time (use on it, or drop n=1 at its feet). (The first wastes run traded one ingot then waited each time: 24 ingots and 6 pearls in 1400 s IGT.) "
                       "Your gold boots keep piglins neutral. Never hit a piglin, never mine gold ore and never open a chest near them (mining gold angers every piglin within about 16 blocks, seen or not). "
                       "Ghasts (big, white, floating, crying) shoot exploding fireballs from far off: get out of their sight at once, the fastest way being to dig in (stairs dy=-2 makes a covered hole in the floor; tunnel n=2 into a wall); shelter only works on flat ground (WastesB-3 tried it on a slope, slid into a dip, placed 1 block and died to the next fireballs). You can also hit a fireball back (hit it as it comes). Piglins avoid zombified piglins and back away from them: throw ingots where the piglins are, away from the zombified ones, and let them come to the gold (piglins walk to gold they see on the ground). Stay out of crimson forests (red trees: hoglins) and bastions (brutes). Lava lakes and falls are common: moves stop at edges and lava. The wastes are full of single-block steps: a plain forward move stops at each one, so walk with keys=forward,jump (or sprint,jump) over rough ground; for a wall of 2+ blocks, tunnel or stairs instead of trying again (Wastes-5 lost 10 minutes on one ledge). Zombified piglins body-block you: walk around them, never hit them. Magma cubes (black-red bouncing cubes) attack: hit them with the axe (hit n=3 gap=12; big ones split into smaller ones) or sprint away standing; never back off crouched or scan while one is on you (Wastes-6 died that way with 4 pearls and a fire resistance potion). "
                       "Pick up the pearls and potions; leave the rest. If no piglin is in sight, scan (pitch 10) and walk the open wastes toward the highest entity counts."),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=1800.0,
        wall_budget_s=5 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit pearls_endermen (gold boots, stone axe, iron pickaxe, cobblestone, netherrack, beef, shield) + 64 gold ingots. Fresh vanilla worlds; nether wastes by /locatebiome.",
    )
)

register(
    SegmentSpec(
        id="WASTES_gold_to_pearls",
        title="Nether wastes start, no gold: mine gold ore safely, craft ingots, barter for 12 ender pearls, defend if piglins anger",
        # the user 2026-10-17: "why would we start with gold? i wanted to see it safely and successfully mine for gold,
        # and be able to defend itself with its shield and sword/axe if it does accidentally anger someone". Same real
        # world start as WASTES_to_pearls (open netherrack in the nearest nether wastes, natural mobs), no piglin group
        # placement, no gold; a crafting table for nuggets -> ingots (3x3).
        setup=ScenarioSetup(scenario="pearls.warped_enderman_cell", variant=0, kit="pearls_endermen", params={"endermen": 0, "prebuilt_cell": False},
                            settle_s=8.0, post_commands=("/replaceitem entity @p hotbar.4 minecraft:crafting_table 1",),
                            biome_start=BiomeStart()),
        start_phase=PhaseId.PEARLS,
        declared_kit="scenario",
        declared_extra={"hotbar.4": ("minecraft:crafting_table", 1)},
        goal=SegmentGoal(
            objectives=_ms("pearls.pearls_12"),
            rationale=("You stand on open netherrack in the nether wastes (the plain red Nether biome) with gold boots on (they keep piglins neutral), a stone axe (hotbar 1), an iron pickaxe, cobblestone and netherrack, food, a shield in the offhand and a crafting table (hotbar 5). You have no gold. "
                       "Get 12 ender pearls by bartering with piglins, with gold you mine yourself, and keep every fire resistance potion they give you (do not drink them). "
                       "1) Gold: nether gold ore (netherrack with yellow-gold flecks) is common in the walls and floors here; each one mined with the pickaxe (mine_at) drops 2-6 gold nuggets: walk over them. Mining gold ore angers EVERY piglin within about 16 blocks, even ones that cannot see you, so before each ore scan (pitch 10) and mine only when no piglin (pink, gold-clad) is within ~16 blocks; zombified piglins (grey-green, rotting) do not care. Never open chests near piglins either. "
                       "2) Ingots: 9 nuggets make 1 ingot on a 3x3 grid: place the crafting table on open floor (hotbar 5, look at the floor, use ticks=1), use it to open it, craft_item item=minecraft:gold_ingot n=<nuggets/9>, close it, and mine the table to take it with you. About 2-3 ores per ingot: mine 20-30 ores, then trade. "
                       "3) Trade: walk to piglins, hold the ingots; a lone piglin: use ticks=1 on it at 2-3 blocks, or drop n=1 at its feet; a group of 2+: drop n=4-6 at their feet. Each looks at an ingot ~6 s, then throws an item toward you (pearls 4-8 at a time, fire resistance rarely); walk over the drops. Piglins back away from zombified piglins: trade away from those. "
                       "4) Defend: if piglins get angry (they shout and run at you; some shoot crossbows), face them with the shield up (use ticks=40 with the axe held blocks melee and arrows from in front), hit the closest when it is in reach (hit n=3 gap=25: the shield goes up between swings; a piglin has 16 HP, about 2 axe hits), or get out of their sight (behind a wall, into a 2-block tunnel) and wait about 30 s for them to calm down. Angry piglins do not trade. Never hit a calm piglin or any zombified piglin (that angers every one around). "
                       "Other dangers: ghasts (big, white, floating) shoot exploding fireballs: get out of sight at once (stairs dy=-2 digs a covered hole; tunnel n=2 into a wall); magma cubes: hit them or sprint away standing; lava lakes and falls (moves stop at edges and lava). Rough ground: moves jump single steps themselves; at a wall of 2+ blocks, tunnel or stairs. Stay out of crimson forests (red trees: hoglins) and bastions (brutes)."),
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=12),)),
        igt_budget_s=3600.0,
        wall_budget_s=6 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit pearls_endermen (gold boots, stone axe, iron pickaxe, cobblestone, netherrack, beef, shield) + a crafting table, no gold. Fresh vanilla worlds; nether wastes by /locatebiome; IGT budget 3600 s (the scenario's own 1800 s limit only records).",
    )
)

register(
    SegmentSpec(
        id="FORTRESS_to_rods",
        title="Fortress start near a blaze spawner: 7 blaze rods, no fire resistance",
        # the user 2026-10-17 (overnight): prove 6-7 blaze rods safely; fortress.blaze_bunker stands the player on
        # fortress bricks ~24 blocks from a blaze spawner, facing it. Its kit's 14 pearls are cleared (not part of this test).
        # approach_distance (default 24): run 1 (Opus, Fort-1, 24) walked 24 blocks of open bridge under a ghast and
        # blazes and died at 28 s IGT, with the shield never raised (fixed adae6cc); runs 2-4 at 10 started in the
        # spawner's line of fire (run 4: on fire at health 16 before its first decision, knocked 3 blocks off its
        # shelter cell). 20: outside the spawner's 16-block activation range. Runs 5-10 at 20 all died on the way in or
        # walled in short of the spawner (Fable R10: stuck in its own start cell): 6, the procedure's nearest, tests the
        # bunker fight itself; the approach is a separate skill
        setup=ScenarioSetup(scenario="fortress.blaze_bunker", variant=0, kit="fortress", settle_s=8.0, params={"approach_distance": 6},
                            post_commands=("/clear @p minecraft:ender_pearl",)),
        start_phase=PhaseId.FORTRESS,
        declared_kit="scenario",
        goal=SegmentGoal(
            objectives=_ms("fortress.rods_7"),
            rationale="You stand on nether-brick in a fortress about 6 blocks from a blaze spawner, facing it, with gold boots on, a stone axe (hotbar 1), an iron pickaxe, cobblestone, food and a shield in the offhand. No fire resistance. Get 7 blaze rods (each blaze kill drops 0-1 rod). Blazes spawn within ~4 blocks of the spawner (mostly within 2) while you are within 16 of it, hover, and shoot 3 fire charges a volley (about 5 damage each, and fire) whenever they see you. Plan: (1) FIRST action: shelter window=true facing the spawner (~2-3 s: cobblestone on all four sides at feet and head height, the head-height window toward it, and a roof: runs 9 and 13 died to blazes shooting down into open cells). (2) Fight from the cell: when F3 names a blaze as the targeted entity it is in reach (3 blocks): hit it at once (hit n=3 gap=25; 20 HP, 9 per axe hit; hit raises the offhand shield between clicks by itself). Do not wall a blaze out that you could hit. Between fights face the window, or a blaze's bearing (the shield blocks by horizontal bearing), with use ticks=40 (axe held: use raises the shield). (3) If no blaze comes within reach for a while, move closer: mine the front feet-level block, step 2-3 blocks toward the spawner (fortress floors run N/S or E/W; never walk diagonally), and shelter again there. Next to the spawner, it can be one wall of the cell. (4) Rods drop where blazes die: after a wave, mine a wall block, step out, walk over them, shelter again. On fire: stay inside, eat to heal; the fire goes out in a few seconds. If you keep burning inside the cell, a fire charge lit a fire at your feet: look straight down (look dpitch=90) and attack ticks=1 to put it out (run 11: 15 -> 4 in 5 s with the shield up). Wither skeletons cannot reach into a 1x1 cell. Runs 1-10 died within 80 s each, in the open or knocked out of half-built cells: cover first, always.",
        ),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7),)),
        igt_budget_s=1200.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="Kit fortress minus its pearls (gold boots, stone axe, iron pickaxe, cobblestone, water bucket, beef, shield). Fresh vanilla worlds; the scenario's own time limit is 1200 s.",
    )
)

register(
    SegmentSpec(
        id="NETHER_continue",
        title="CONTINUE in the Nether: carry on where the last attempt stopped, for 13 ender pearls or 7 blaze rods",
        setup=ScenarioSetup(scenario="continue", settle_s=3.0, stop_scenario_after=False),
        start_phase=PhaseId.NETHER_SEARCH,
        declared_kit=None,
        goal=SegmentGoal(
            objectives=_ms("nether.warped_forest_recorded", "pearls.pearls_12", "fortress.rods_7"),
            rationale="Continue the run in the Nether where it stopped (read your inventory and position first). Get EITHER 13 ender pearls (endermen in a warped forest drop them; bartering gold with piglins at a bastion also works) OR 7 blaze rods (blazes at a nether fortress). Craft a stone sword if you have none. pie_scan shows whether a fortress spawner or bastion chests are loaded nearby and which way the mobs are." + _carry_note(),
        ),
        exit_gate=ExitGate(any_of=(GatePredicate(kind="inventory_min", items=("minecraft:ender_pearl",), count=13),
                                   GatePredicate(kind="inventory_min", items=("minecraft:blaze_rod",), count=7))),
        igt_budget_s=2400.0,
        wall_budget_s=4 * 3600.0,
        knowledge_mode="phase_cards",
        notes="The user 2026-10-13: when a run is stuck, fix generally and continue the same world on the new code. The goal of NETHER_to_pearls, in place.",
    )
)

# Claude in command with tick-freeze think pauses: tour smokes ran at 8-12 wall seconds per IGT second (Opus
# directive on every alarm / failed skill, ~15-25 s each), so the default 6x + 60 s wall budget would end
# attempts long before their IGT budget. Tour segments get 12x + 120 s unless they set their own.
TOUR_WALL_FACTOR = 12.0
for _id in ("S2_portal", "S3_nether_find", "S4a_bastion_gold_barter", "S4a0_bastion_loot", "S4b_fortress_blaze", "S5a_eyes",
            "S5b_stronghold_entry", "S5c_portal_room", "S6_end_dragon", "S6p_dragon_perch", "S6c_dragon_crystals"):
    _s = CATALOGUE[_id]
    if _s.wall_budget_s is None:
        CATALOGUE[_id] = _s.model_copy(update={"wall_budget_s": _s.igt_budget_s * TOUR_WALL_FACTOR + 120.0})

__all__ = [
    "CATALOGUE",
    "ExitGate",
    "GatePredicate",
    "ITEM_GROUPS",
    "ScenarioSetup",
    "SegmentGoal",
    "SegmentSpec",
    "declared_inventory",
    "expand_items",
    "get_segment",
    "kit_player_slot",
    "load_kit",
    "register",
    "scenario_definition",
]
