"""Route segments S1-S6 for Commander evaluation (docs/COMMANDER.md section 12), registered in the
live segment catalogue (:mod:`rsg.live.spec`).

Each segment starts from a practice-mod scenario with a declared kit and is scored by the arena's
oracle exit gate. [R9]: each scenario's variants are split into dev (tuning) and held-out (the
"done" claim needs them too); TRAINING and VALIDATION arms are reported side by side.

In commander mode the segment goal is the root of the Commander's objective stack (passed as
``CommanderConfig.segment_goal``); the director does not submit it as a directive.
"""

from __future__ import annotations

from dataclasses import dataclass

from rsg.core.knowledge import PhaseId
from rsg.live.spec import CATALOGUE, ExitGate, GatePredicate, ScenarioSetup, SegmentGoal, SegmentSpec, register


@dataclass(frozen=True)
class SegmentPlan:
    segment: str
    scenarios: tuple[tuple[str, int], ...]  # (scenario id, variants)
    goal: str
    dev: tuple[int, ...]
    held_out: tuple[int, ...]
    start_kit: str


def _split(n: int) -> tuple[tuple[int, ...], tuple[int, ...]]:
    held = max(1, n // 4) if n >= 4 else 0
    return tuple(range(n - held)), tuple(range(n - held, n))


def _spec(sid: str, title: str, scenario: str, phase: PhaseId, gate: tuple[GatePredicate, ...], igt: float, goal: str, kit: str | None = "scenario", extra: dict | None = None) -> SegmentSpec:
    return SegmentSpec(
        id=sid,
        title=title,
        setup=ScenarioSetup(scenario=scenario, variant=0, settle_s=6.0),
        start_phase=phase,
        declared_kit=kit,
        declared_extra=extra or {},
        goal=SegmentGoal(rationale=goal),
        exit_gate=ExitGate(all_of=gate),
        igt_budget_s=igt,
        knowledge_mode="none",
        notes="Commander route segment (docs/COMMANDER.md 12).",
    )


SEGMENTS: dict[str, SegmentPlan] = {}


def _add(spec: SegmentSpec, scenarios: tuple[tuple[str, int], ...], kit: str) -> None:
    if spec.id not in CATALOGUE:
        register(spec)
    if spec.setup.anchor_set is not None:
        # the variant is an index into the spawn-anchor set; its own dev / held-out split (rsg.live.anchors)
        from rsg.live.anchors import get_set

        aset = get_set(spec.setup.anchor_set)
        scenarios = ((f"{scenarios[0][0]}@{aset.id}", len(aset.anchors)),) + tuple(scenarios[1:])
        dev, held = tuple(aset.dev), tuple(aset.held_out)
    else:
        dev, held = _split(scenarios[0][1])
    SEGMENTS[spec.id] = SegmentPlan(spec.id, scenarios, spec.goal.rationale or spec.title, dev, held, kit)


INV = "inventory_min"
_add(
    CATALOGUE["S1_wood_to_stone"] if "S1_wood_to_stone" in CATALOGUE else _spec("S1_wood_to_stone", "S1: wood to stone tools", "spawn.structureless", PhaseId.OVERWORLD_KIT, (GatePredicate(kind=INV, items=("minecraft:stone_pickaxe",)), GatePredicate(kind=INV, items=("minecraft:stone_axe",))), 600, "stone pickaxe and stone axe"),
    (("spawn.structureless", 8),),
    "none",
)
_add(
    _spec(
        "S2_iron_bucket_flint", "S2: iron, bucket, flint and steel", "spawn.village_golem", PhaseId.OVERWORLD_KIT,
        (GatePredicate(kind=INV, items=("minecraft:bucket", "minecraft:water_bucket", "minecraft:lava_bucket")), GatePredicate(kind=INV, items=("minecraft:flint_and_steel",))),
        900, "Get iron (golem / shipwreck / ruined portal / caves), then a bucket and flint and steel.",
        extra={"hotbar.0": ("minecraft:stone_pickaxe", 1), "hotbar.1": ("minecraft:stone_axe", 1)},
    ),
    (("spawn.village_golem", 8), ("spawn.shipwreck_treasure", 8), ("spawn.ruined_portal", 8)),
    "stone tools",
)
_add(
    _spec("S3_portal", "S3: build and light the portal", "portal.lava_pool_cast", PhaseId.PORTAL, (GatePredicate(kind="scenario_outcome", outcome="success"),), 600, "Cast an obsidian portal at the lava with the bucket, light it, set the base."),
    (("portal.lava_pool_cast", 8), ("portal.cave_lava_cast", 8)),
    "portal_cast",
)
_add(
    _spec("S4a_find_structure", "S4a: find a bastion or fortress", "nether.structure_search", PhaseId.NETHER_SEARCH, (GatePredicate(kind="scenario_outcome", outcome="success"),), 900, "Secure the arrival and reach a bastion or a fortress."),
    (("nether.structure_search", 8), ("nether.arrival", 8)),
    "nether_entry",
)
_add(
    _spec("S4b_pearls", "S4b: ender pearls", "pearls.barter_booth", PhaseId.PEARLS, (GatePredicate(kind=INV, items=("minecraft:ender_pearl",), count=10),), 1200, "Get at least 10 ender pearls (booth barter or endermen)."),
    (("pearls.barter_booth", 4), ("pearls.warped_enderman_cell", 4), ("bastion.housing", 4)),
    "pearls_barter",
)
_add(
    _spec("S4c_blaze_rods", "S4c: blaze rods", "fortress.blaze_bunker", PhaseId.FORTRESS, (GatePredicate(kind=INV, items=("minecraft:blaze_rod",), count=6),), 900, "Get at least 6 blaze rods from a spawner bunker."),
    (("fortress.blaze_bunker", 8),),
    "fortress",
)
_add(
    _spec("S5_eyes_stronghold", "S5: eyes and the stronghold", "exit.eye_triangulation", PhaseId.EXIT_LOCATE, (GatePredicate(kind="scenario_outcome", outcome="success"),), 900, "Triangulate the stronghold and reach the portal room."),
    (("exit.eye_triangulation", 16), ("stronghold.entry", 8), ("stronghold.portal_room", 8)),
    "eye_throw",
)
_add(
    _spec("S6_end", "S6: the End", "end.arrival", PhaseId.END_ARRIVAL, (GatePredicate(kind="scenario_outcome", outcome="success"),), 900, "Reach the island, shoot every crystal, kill the perched dragon."),
    (("end.arrival", 5), ("end.crystals_intact", 1), ("end.dragon_perch", 1)),
    "dragon",
)


def segment_ids() -> list[str]:
    return list(SEGMENTS)


def describe() -> list[str]:
    out = []
    for sid, sp in SEGMENTS.items():
        spec = CATALOGUE[sid]
        scen = ", ".join(f"{s} ({n})" for s, n in sp.scenarios)
        out.append(f"{sid:22s} phase={spec.start_phase.value:14s} igt<={spec.igt_budget_s:.0f}s kit={sp.start_kit:14s} dev={list(sp.dev)} held_out={list(sp.held_out)}\n    scenarios: {scen}\n    gate: {spec.exit_gate.describe()}\n    goal: {sp.goal}")
    return out


__all__ = ["SEGMENTS", "SegmentPlan", "describe", "segment_ids"]
