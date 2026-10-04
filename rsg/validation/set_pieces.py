"""The five set-piece scenarios of build B3, on a real 1.16.1 server.

| Set piece | Skills under test | Judged by (ground truth) | Time limit from |
|---|---|---|---|
| ``portal_cast`` | ``portal.prepare_pool``, ``portal.cast``, ``portal.light`` | 10 obsidian frame cells + 6 lit portal cells, no death | ``portal.bucket_cast_order`` time box (conservative value) |
| ``booth_barter`` | ``nether.booth_barter`` | pearls gained >= the pearls exit gate, no death | ``phases.yaml`` pearls ``barter`` budget (upper) |
| ``spawner_bunker`` | ``nether.spawner_bunker`` | blaze rods gained >= the fortress exit gate, no death | ``phases.yaml`` fortress ``blazes`` budget (upper) |
| ``two_throw_triangulation`` | ``endgame.throw_and_align``, ``endgame.triangulate`` | player ends in the stronghold's target chunk, no death | ``phases.yaml`` exit_locate ``overland`` budget (upper) |
| ``sitting_dragon_fight`` | ``endgame.first_perch_watch``, ``endgame.perch_melee``, ``endgame.exit_portal`` | no ender dragon left in the End, no death | ``phases.yaml`` dragon ``total`` budget (upper) |

The pass target is ``set_piece_pass_rate_after_retries_min`` (0.99) from benchmarks.yaml, scored
after retries over at least 100 trials (:mod:`rsg.validation.trials`). Each setup builds a fresh
arena with server commands, gives the kit, records anchors and baselines, and hands the subject
only what a player would know at that point: each spec's ``subject_anchor_keys`` allow-list
names the site positions a practice map would show (the triangulation subject learns nothing
about the stronghold the judge located). Exit-gate counts and time limits are read from
``phases.yaml`` and the fact base, never written here.

The spawner bunker has two branches, as in the playbook: fire resistance if a potion exists,
a raised shield if not (``params["fire_resistance"]``, default ``False``). Scores are reported
per branch and only the harder no-potion branch can meet the target. On the RCON driver the
dedicated server never pauses, so its scores are labelled ``realtime`` (``TrialScore.timing_tier``).

The booth barter can add baby piglins (``baby_fraction`` / ``baby_piglins``; V12 uses the fact
``piglin.baby_fraction``); its observer counts the barters (rising edges of an adult holding
gold, via scoreboard tags), the adults served and the gold left on the ground, all from the
server.

The rsg-practice mod defines the same set pieces as practice scenarios (``practice_scenario``);
the M09 SimBody versions are named in ``sim_scenario`` and run by the skill modules' own tests.
"""

from __future__ import annotations

import asyncio
import math
from typing import Any, Mapping

from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase, PhaseTable, load_phase_table
from rsg.core.units import Dimension

from . import commands as C
from .checks import CheckKind, GroundTruthCheck
from .driver import DriverCapability, ValidationDriver
from .errors import ScenarioAborted
from .events import SetPieceTrialFinished
from .evidence import EvidenceStore
from .lab import Lab
from .trials import SubjectAgent, TrialRecord, TrialRunner, TrialScore, TrialSpec

PORTAL_CAST = "portal_cast"
BOOTH_BARTER = "booth_barter"
SPAWNER_BUNKER = "spawner_bunker"
TRIANGULATION = "two_throw_triangulation"
SITTING_DRAGON = "sitting_dragon_fight"
SET_PIECE_IDS: tuple[str, ...] = (PORTAL_CAST, BOOTH_BARTER, SPAWNER_BUNKER, TRIANGULATION, SITTING_DRAGON)

FRAME_STATES: tuple[str, ...] = ("obsidian", "cobblestone", "stone", "lava", "water", "nether_portal")
"""Blocks the portal observer distinguishes in a frame cell (anything else reads as ``other``)."""


class SetPieceSpec(TrialSpec):
    """A B3 set piece."""


def exit_gate_min(table: PhaseTable, phase: str, item: str) -> int:
    for gi in table.phase(phase).exit_gate.items:
        if gi.item == item:
            return gi.min
    raise KeyError(f"{phase} exit gate has no {item}")


def budget_upper_s(table: PhaseTable, phase: str, key: str) -> float:
    return float(table.phase(phase).budget_minutes[key][1]) * 60.0


def portal_time_box_s(facts: FactBase) -> float:
    """The cast time box: the conservative branch of ``portal.bucket_cast_order``."""
    cons = facts.get("portal.bucket_cast_order").conservative_value
    if not isinstance(cons, dict) or "time_box_s" not in cons:
        raise KeyError("portal.bucket_cast_order has no time_box_s in its conservative value")
    return float(cons["time_box_s"])


def _no_death() -> GroundTruthCheck:
    return GroundTruthCheck(kind=CheckKind.NO_NEW_DEATH, name="no_death")


def build_set_pieces(facts: FactBase, table: PhaseTable | None = None) -> dict[str, SetPieceSpec]:
    """The five specs with targets and limits from ``phases.yaml`` and the fact base."""
    t = table or load_phase_table()
    pearls = exit_gate_min(t, "pearls", "minecraft:ender_pearl")
    rods = exit_gate_min(t, "fortress", "minecraft:blaze_rod")
    specs = [
        SetPieceSpec(
            id=PORTAL_CAST,
            title="Bucket portal cast at a lava pool",
            skills=("portal.prepare_pool", "portal.cast", "portal.light"),
            dimension=Dimension.OVERWORLD,
            kit={"minecraft:bucket": 1, "minecraft:water_bucket": 1, "minecraft:flint_and_steel": 1, "minecraft:dirt": 32, "minecraft:iron_pickaxe": 1},
            checks=(
                GroundTruthCheck(kind=CheckKind.BLOCKS_ARE, name="frame_obsidian", anchor="frame", block="obsidian"),
                GroundTruthCheck(kind=CheckKind.BLOCKS_ARE, name="portal_lit", anchor="portal_interior", block="nether_portal"),
                _no_death(),
            ),
            time_limit_s=portal_time_box_s(facts),
            practice_scenario="portal.lava_pool_cast",
            sim_scenario="lava_pool_portal_site",
            validation_ids=("V01",),
            subject_anchor_keys=("origin", "pool", "water", "frame", "portal_interior", "axis"),
        ),
        SetPieceSpec(
            id=BOOTH_BARTER,
            title="Booth barter near adult piglins",
            skills=("nether.booth_barter",),
            dimension=Dimension.NETHER,
            kit={"minecraft:gold_ingot": 128, "minecraft:cobblestone": 64, "minecraft:iron_pickaxe": 1},
            checks=(GroundTruthCheck(kind=CheckKind.ITEM_GAIN_AT_LEAST, name="pearls", item="minecraft:ender_pearl", count=pearls), _no_death()),
            time_limit_s=budget_upper_s(t, "pearls", "barter"),
            practice_scenario="pearls.barter_booth",
            sim_scenario="booth_barter_site",
            validation_ids=("V12",),
            subject_anchor_keys=("origin", "booth_site", "piglins"),
        ),
        SetPieceSpec(
            id=SPAWNER_BUNKER,
            title="Blaze spawner bunker",
            skills=("nether.spawner_bunker",),
            dimension=Dimension.NETHER,
            kit={"minecraft:stone_axe": 1, "minecraft:cobblestone": 64, "minecraft:cooked_beef": 16},
            checks=(GroundTruthCheck(kind=CheckKind.ITEM_GAIN_AT_LEAST, name="rods", item="minecraft:blaze_rod", count=rods), _no_death()),
            time_limit_s=budget_upper_s(t, "fortress", "blazes"),
            practice_scenario="fortress.blaze_bunker",
            sim_scenario="spawner_bunker_site",
            validation_ids=("V03", "V04", "V17"),
            subject_anchor_keys=("origin", "spawner"),
            branch_param="fire_resistance",
            branch_default=False,
            deciding_branch=False,
        ),
        SetPieceSpec(
            id=TRIANGULATION,
            title="Two-throw triangulation with a sinking-eye confirmation",
            skills=("endgame.throw_and_align", "endgame.triangulate"),
            dimension=Dimension.OVERWORLD,
            kit={"minecraft:ender_eye": 16, "minecraft:cooked_beef": 16, "minecraft:iron_pickaxe": 1, "minecraft:water_bucket": 1, "minecraft:cobblestone": 64},
            checks=(GroundTruthCheck(kind=CheckKind.PLAYER_IN_CHUNK, name="in_target_chunk", anchor="stronghold_chunk", radius=0), _no_death()),
            time_limit_s=budget_upper_s(t, "exit_locate", "overland"),
            practice_scenario="exit.eye_triangulation",
            sim_scenario="stronghold_dig_site",
            validation_ids=("V11",),
            subject_anchor_keys=("start",),
        ),
        SetPieceSpec(
            id=SITTING_DRAGON,
            title="Sitting-dragon fight (crystals already destroyed)",
            skills=("endgame.first_perch_watch", "endgame.perch_melee", "endgame.exit_portal"),
            dimension=Dimension.END,
            kit={"minecraft:stone_axe": 1, "minecraft:cooked_beef": 16, "minecraft:cobblestone": 64, "minecraft:bow": 1, "minecraft:arrow": 64},
            checks=(
                GroundTruthCheck(kind=CheckKind.ENTITY_ABSENT, name="dragon_dead", selector=C.selector("@e", type="ender_dragon"), dimension=Dimension.END),
                _no_death(),
            ),
            time_limit_s=budget_upper_s(t, "dragon", "total"),
            requires=frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS, DriverCapability.WORLD_ROTATION}),
            practice_scenario="end.dragon_perch",
            sim_scenario="perched_dragon",
            validation_ids=("V05", "V06"),
            subject_anchor_keys=("fountain",),
        ),
    ]
    return {s.id: s for s in specs}


# --- geometry ------------------------------------------------------------------------------------------------------


def trial_origin(params: Mapping[str, Any], trial: int) -> tuple[int, int, int]:
    """Arena origin of a trial: a fresh site per trial (``base`` + ``trial`` x ``stride`` along X)."""
    bx, by, bz = (int(v) for v in params.get("base", (20_000, 100, 20_000)))
    return bx + trial * int(params.get("stride", 64)), by, bz


def portal_frame(origin: tuple[int, int, int]) -> tuple[list[list[int]], list[list[int]]]:
    """The 10 frame cells (no corners) and 6 interior cells of a 4x5 portal in the X axis at ``z - 2``."""
    x, y, z = origin
    fz = z - 2
    frame = [[x - 1, y, fz], [x, y, fz], [x - 1, y + 4, fz], [x, y + 4, fz]]
    frame += [[x - 2, y + dy, fz] for dy in (1, 2, 3)] + [[x + 1, y + dy, fz] for dy in (1, 2, 3)]
    interior = [[x + dx, y + dy, fz] for dx in (-1, 0) for dy in (1, 2, 3)]
    return frame, interior


async def _baselines(lab: Lab, items: tuple[str, ...]) -> dict[str, Any]:
    return {"baseline_items": {i: await lab.item_count(i) for i in items}, "deaths_before": await lab.deaths()}


# --- setups --------------------------------------------------------------------------------------------------------


async def setup_portal_cast(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin(params, trial)
    await lab.set_difficulty("easy")
    await lab.set_gamerule("doFireTick", False)
    await lab.platform(x, y - 2, z, 10, "stone", clear_height=1)
    await lab.platform(x, y - 1, z, 10, "stone", clear_height=8)
    lw, ld = int(params.get("pool_width", 5)), int(params.get("pool_depth", 3))
    pool = [x + 3, y - 1, z + 3, x + 3 + lw - 1, y - 1, z + 3 + ld - 1]
    await lab.fill(*pool, "lava")
    await lab.setblock(x - 5, y - 1, z + 4, "water")
    frame, interior = portal_frame((x, y, z))
    await lab.prepare_subject()
    await lab.give_kit(spec.kit)
    await lab.teleport(x + 0.5, y, z + 0.5, 180.0, 20.0)
    return {
        "origin": [x, y, z], "pool": pool, "pool_sources": lw * ld, "water": [x - 5, y - 1, z + 4],
        "frame": frame, "portal_interior": interior, "axis": "x",
        **await _baselines(lab, ("minecraft:obsidian",)),
    }


async def observe_portal_frame(lab: Lab, anchors: Mapping[str, Any], stop: asyncio.Event, *, poll_ticks: int = 10) -> dict[str, Any]:
    """Poll the frame cells during a cast and record every state change (V01 placement outcomes)."""
    cells = [tuple(c) for c in anchors.get("frame", [])]
    last: dict[tuple[int, ...], str] = {}
    events: list[dict[str, Any]] = []
    t0 = await lab.game_time()
    while True:
        for c in cells:
            found = await lab.block_at(int(c[0]), int(c[1]), int(c[2]), FRAME_STATES)
            state = found or "air_or_other"
            if last.get(c) != state:
                events.append({"cell": list(c), "from": last.get(c), "to": state, "tick": await lab.game_time() - t0})
                last[c] = state
        if stop.is_set():
            break
        await lab.wait_ticks(poll_ticks)
    results = [e for e in events if e["to"] in ("obsidian", "cobblestone", "stone")]
    mined = [e for e in events if e["from"] in ("cobblestone", "stone") and e["to"] == "air_or_other"]
    return {
        "events": events,
        "placements": [{"cell": e["cell"], "result": e["to"], "tick": e["tick"]} for e in results],
        "lava_placements": sum(1 for e in events if e["to"] == "lava"),
        "water_placements": sum(1 for e in events if e["to"] == "water"),
        "mined_failures": len(mined),
    }


ADULT_TAG = "rsgv_adult"
BABY_TAG = "rsgv_baby"
SERVED_TAG = "rsgv_served"
ADMIRING_OBJECTIVE = "rsgv_adm"
BARTER_OBJECTIVE = "rsgv_cnt"
BARTER_HOLDER = "#barters"
HOLDS_GOLD: dict[str, Any] = {"HandItems": [{"id": "minecraft:gold_ingot"}]}
"""A piglin admiring gold holds it (1.16.1 puts it in the off hand; the list match accepts either hand)."""


def _adults(**extra: Any) -> str:
    return C.selector("@e", type="piglin", tag=ADULT_TAG, **extra)


def _adults_not_holding() -> str:
    return f"@e[type=minecraft:piglin,tag={ADULT_TAG},nbt=!{C.snbt(HOLDS_GOLD)}]"


def booth_counts(params: Mapping[str, Any]) -> tuple[int, int]:
    """``(adults, babies)`` of a booth arena: ``piglins`` in total, ``baby_piglins`` or ``baby_fraction`` of them babies."""
    total = int(params.get("piglins", 3))
    if "baby_piglins" in params:
        babies = int(params["baby_piglins"])
    else:
        babies = int(round(total * float(params.get("baby_fraction", 0.0))))
    babies = max(0, min(total, babies))
    return total - babies, babies


async def setup_booth_barter(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (2_000, 80, 2_000), **params}, trial)
    nether = Dimension.NETHER
    await lab.set_difficulty("easy")
    await lab.platform(x, y - 1, z, 12, "netherrack", clear_height=6, dimension=nether)
    adults, babies = booth_counts(params)
    total = adults + babies
    spots = []
    for i in range(total):
        baby = i >= adults
        a = 2 * math.pi * i / max(1, total)
        px, pz = x + 5 * math.cos(a), z + 5 * math.sin(a)
        spots.append([round(px, 2), y, round(pz, 2)])
        nbt = {"IsBaby": baby, "PersistenceRequired": True, "IsImmuneToZombification": True, "Tags": [BABY_TAG if baby else ADULT_TAG]}
        await lab.summon("piglin", px, y, pz, nbt, dimension=nether)
    for obj in (ADMIRING_OBJECTIVE, BARTER_OBJECTIVE):
        await lab.ensure_objective(obj, "dummy")
    await lab.cmd(C.scoreboard_set(_adults(), ADMIRING_OBJECTIVE, 0), check=False)
    await lab.cmd(C.scoreboard_set(BARTER_HOLDER, BARTER_OBJECTIVE, 0))
    await lab.prepare_subject()
    await lab.give_kit(spec.kit)
    await lab.equip("armor.feet", "golden_boots")
    await lab.teleport(x + 0.5, y, z + 0.5, 0.0, 0.0, dimension=nether)
    return {
        "origin": [x, y, z], "booth_site": [x, y, z], "piglins": spots, "adult_piglins": adults, "baby_piglins": babies,
        **await _baselines(lab, ("minecraft:ender_pearl", "minecraft:gold_ingot")),
    }


async def _barter_poll(lab: Lab) -> None:
    """Count rising edges of adults holding gold (one barter each) and tag the adults served."""
    await lab.cmd(C.execute_as(_adults(nbt=HOLDS_GOLD, scores=f"{{{ADMIRING_OBJECTIVE}=0}}"), C.entity_scores_add(BARTER_HOLDER, BARTER_OBJECTIVE, 1)), check=False)
    await lab.cmd(C.tag_add(_adults(nbt=HOLDS_GOLD), SERVED_TAG), check=False)
    await lab.cmd(C.scoreboard_set(_adults(nbt=HOLDS_GOLD), ADMIRING_OBJECTIVE, 1), check=False)
    await lab.cmd(C.scoreboard_set(_adults_not_holding(), ADMIRING_OBJECTIVE, 0), check=False)


async def observe_barter(lab: Lab, anchors: Mapping[str, Any], stop: asyncio.Event, *, poll_ticks: int = 20) -> dict[str, Any]:
    """Pearls gained, ingots spent, barters and adults served over time (V12 throughput), from the server.

    A barter is counted when an adult piglin starts holding gold (it admires for 6 s, longer than
    the poll interval, so no admiration is missed; two back-to-back admirations of one piglin can
    merge, which only ever overstates the loss). ``items_lost`` = ingots spent - barters: gold a
    baby took, gold left on the ground, gold still held at the end.
    """
    base = anchors.get("baseline_items", {})
    series: list[dict[str, Any]] = []
    t0 = await lab.game_time()
    while True:
        await _barter_poll(lab)
        series.append({
            "tick": await lab.game_time() - t0,
            "pearls": await lab.item_count("minecraft:ender_pearl") - int(base.get("minecraft:ender_pearl", 0)),
            "ingots_spent": int(base.get("minecraft:gold_ingot", 0)) - await lab.item_count("minecraft:gold_ingot"),
        })
        if stop.is_set():
            break
        await lab.wait_ticks(poll_ticks)
    barters = C.parse_score(await lab.text(C.scoreboard_get(BARTER_HOLDER, BARTER_OBJECTIVE))) or 0
    served = await lab.count(C.selector("@e", type="piglin", tag=SERVED_TAG))
    adults = int(anchors.get("adult_piglins", len(anchors.get("piglins", []))))
    site = anchors.get("booth_site") or anchors.get("origin") or [0, 0, 0]
    gold_sel = C.selector("@e", type="item", distance="..16", nbt={"Item": {"id": "minecraft:gold_ingot"}})
    dropped = C.parse_execute_count(await lab.text(C.in_dimension(Dimension.NETHER, f"execute positioned {C.xyz(*site)} if entity {gold_sel}")))
    spent = series[-1]["ingots_spent"] if series else 0
    return {
        "series": series,
        "piglins": len(anchors.get("piglins", [])),
        "adult_piglins": adults,
        "baby_piglins": int(anchors.get("baby_piglins", 0)),
        "barters": barters,
        "piglins_served": min(served, adults),  # the arena's adult count is an upper bound
        "gold_on_ground": dropped,
        "items_lost": max(0, int(spent) - int(barters)),
    }


async def setup_spawner_bunker(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (-2_000, 70, 2_000), **params}, trial)
    nether = Dimension.NETHER
    await lab.set_difficulty("easy")
    await lab.platform(x, y - 1, z, 16, "nether_bricks", clear_height=8, dimension=nether)
    await lab.setblock(x, y, z, 'spawner{SpawnData:{id:"minecraft:blaze"}}', dimension=nether)
    approach = int(params.get("approach_distance", 24))
    await lab.prepare_subject()
    await lab.give_kit(spec.kit)
    if bool(spec.branch_of(params)):  # the playbook: fire resistance if a potion exists ...
        await lab.give("potion", 1, {"Potion": "minecraft:fire_resistance"})
    else:  # ... a raised shield if not (the harder, deciding branch)
        await lab.equip("weapon.offhand", "shield")
    await lab.teleport(x + approach + 0.5, y, z + 0.5, 90.0, 0.0, dimension=nether)
    return {"origin": [x, y, z], "spawner": [x, y, z], **await _baselines(lab, ("minecraft:blaze_rod",))}


async def setup_triangulation(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    await lab.set_difficulty("easy")
    found = await lab.locate("stronghold", at=(0.0, 64.0, 0.0), dimension=Dimension.OVERWORLD)
    if found is None:
        raise ScenarioAborted("no stronghold found from the origin")
    sx, sz = found.x, found.z
    dist = float(params.get("start_distance", 1000.0))
    bearing = math.radians(float(params.get("bearing_deg", 45.0 * trial)))
    px, pz = sx + dist * math.cos(bearing), sz + dist * math.sin(bearing)
    await lab.prepare_subject()
    await lab.give_kit(spec.kit)
    await lab.cmd(C.spreadplayers(px, pz, lab.player, dimension=Dimension.OVERWORLD))
    return {
        "stronghold_start": [sx, sz], "stronghold_chunk": [sx >> 4, sz >> 4], "start": [round(px, 1), round(pz, 1)],
        **await _baselines(lab, ("minecraft:ender_eye",)),
    }


async def setup_sitting_dragon(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    end = Dimension.END
    if trial > 0 or params.get("rotate_first", False):
        await lab.driver.new_world(None)
    await lab.set_difficulty("easy")
    alive = await lab.count(C.selector("@e", type="ender_dragon"), dimension=end)
    if alive == 0:
        raise ScenarioAborted("no live ender dragon in this world (the End must be fresh)")
    await lab.cmd(C.in_dimension(end, C.kill(C.selector("@e", type="end_crystal"))), check=False)
    await lab.prepare_subject()
    await lab.give_kit(spec.kit)
    await lab.cmd(C.spreadplayers(0, 20, lab.player, dimension=end))
    return {"fountain": [0, 0], **await _baselines(lab, ())}


SETUPS = {
    PORTAL_CAST: setup_portal_cast,
    BOOTH_BARTER: setup_booth_barter,
    SPAWNER_BUNKER: setup_spawner_bunker,
    TRIANGULATION: setup_triangulation,
    SITTING_DRAGON: setup_sitting_dragon,
}

OBSERVERS = {PORTAL_CAST: observe_portal_frame, BOOTH_BARTER: observe_barter}


def _event(spec_id: str, trial: int, attempts: int, passed: bool | None, detail: dict[str, Any]) -> SetPieceTrialFinished:
    return SetPieceTrialFinished(set_piece=spec_id, trial=trial, attempts=attempts, passed=passed, detail=detail)


class SetPieceRunner:
    """Run the B3 set pieces: ``await runner.run(PORTAL_CAST, trials=100)``."""

    def __init__(
        self,
        driver: ValidationDriver,
        subject: SubjectAgent | None,
        facts: FactBase,
        *,
        table: PhaseTable | None = None,
        bus: EventBus | None = None,
        evidence: EvidenceStore | None = None,
    ) -> None:
        self.specs = build_set_pieces(facts, table)
        self.engine = TrialRunner(driver, subject, SETUPS, observers=OBSERVERS, bus=bus, evidence=evidence, event_factory=_event, facts=facts)

    async def run(self, set_piece: str, *, trials: int | None = None, params: Mapping[str, Any] | None = None, target: float | None = None) -> tuple[TrialScore, list[TrialRecord]]:
        return await self.engine.run(self.specs[set_piece], trials=trials, params=params, target=target)
