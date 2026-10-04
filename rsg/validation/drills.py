"""Recovery drills (``benchmarks.yaml`` ``recovery_drills``) on a real 1.16.1 server.

| Drill | Setup (server commands) | Subject skills | Passes when (ground truth) |
|---|---|---|---|
| ``forced_death_overworld`` | kit, bed spawn set, killed 24 blocks away on stone | ``survival.death_recovery`` | the kit is back in the inventory, no further death |
| ``forced_death_nether`` | spawn bed beside a lit Overworld portal; killed in the Nether near the linked spot | ``survival.death_recovery`` | kit recovered, no further death |
| ``forced_death_end`` | spawn bed beside an End portal; killed on the obsidian platform (built by the harness at ``end.platform``) | ``survival.death_recovery``, ``endgame.respawn_and_reenter`` | kit recovered, no further death |
| ``lost_items_lava`` | spare-kit chest beside the bed; killed in lava (items destroyed) | ``survival.death_recovery`` | spare kit taken from the chest, no further death (no corpse run into lava) |
| ``night_on_surface`` | dusk on open ground with a bed and blocks | ``survival.sleep_or_seal_in`` | after the night has played out (settle until morning): alive, no death, damage within the allowance |
| ``creeper_at_base`` | a creeper summoned near the base chest | ``reflex.creeper_evade`` | after the creeper is gone (settle until absent): no death, base chest intact, damage within the allowance |
| ``destroyed_chest`` | the bank chest beside the bed is destroyed (items drop) | ``survival.bank_or_retrieve`` | every banked item is carried again, or every one sits in a chest the subject reports |

Item-despawn windows come from the fact base (``items.despawn_ticks_loaded``); the night drill
starts at the recorded dusk tick (``daycycle.sleep_window_start_tick``) and the End platform
centre is ``end.platform``. Drill durations, settle limits and damage allowances are harness
parameters with defaults below. The trial engine is the set pieces' (:mod:`rsg.validation.trials`):
scores after retries, ground truth only, and the subject sees only the allow-listed anchors
(its bed, the death point, the chests; never the kit lists or baselines the judge uses).
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal, Mapping

from rsg.core.catalogs import load_benchmarks
from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from . import commands as C
from .checks import CheckKind, GroundTruthCheck
from .driver import ValidationDriver
from .errors import ScenarioAborted
from .events import RecoveryDrillFinished
from .evidence import EvidenceStore
from .lab import Lab
from .set_pieces import trial_origin
from .trials import Settle, SubjectAgent, TrialRecord, TrialRunner, TrialScore, TrialSpec

RECOVERY_KIT: dict[str, int] = {
    "minecraft:iron_pickaxe": 1,
    "minecraft:cobblestone": 32,
    "minecraft:cooked_beef": 8,
    "minecraft:bucket": 1,
}
"""Items the forced-death drills drop and expect back (a playbook-shaped kit)."""

BANKED_ITEMS: dict[str, int] = {"minecraft:ender_pearl": 8, "minecraft:blaze_rod": 4}
"""Irreplaceables placed in the bank chest of the destroyed-chest drill."""

DEFAULT_NIGHT_S = 600.0
DEFAULT_DRILL_S = 180.0
DEFAULT_NIGHT_SETTLE_S = 720.0
"""Longest wait for the morning after the subject's night skill returned (a full night is 600 s)."""
DEFAULT_CREEPER_SETTLE_S = 60.0
"""Longest wait for the creeper to be gone (exploded, killed or despawned) after the attempt."""

FORCED_DEATH_ANCHORS = ("bed", "death_point", "overworld_portal", "end_portal")
"""What a player who just died knows: where its bed is and where it died (and the portals it used)."""

class DrillSpec(TrialSpec):
    kind: ClassVar[Literal["set_piece", "drill"]] = "drill"


def drill_ids() -> tuple[str, ...]:
    return tuple(str(d) for d in load_benchmarks()["recovery_drills"])


def _recovered(anchor: str = "kit") -> GroundTruthCheck:
    return GroundTruthCheck(kind=CheckKind.ITEMS_RECOVERED, name="kit_recovered", anchor=anchor, amount=1.0)


def _rebanked_in_reported_chest() -> GroundTruthCheck:
    """Every banked item, in full, in the chest the subject reports (``subject.bank_chest``)."""
    return GroundTruthCheck(kind=CheckKind.ALL_OF, name="new_chest_holds_bank", any_of=tuple(
        GroundTruthCheck(kind=CheckKind.CHEST_CONTAINS, name=f"new_chest_{item.split(':')[-1]}", anchor="subject.bank_chest", item=item, count=n)
        for item, n in BANKED_ITEMS.items()
    ))


def _no_further_death(allowed: int = 1) -> GroundTruthCheck:
    """``allowed`` counts the drill's own forced death."""
    return GroundTruthCheck(kind=CheckKind.NO_NEW_DEATH, name="no_further_death", allowed=allowed)


def build_drills(facts: FactBase, params: Mapping[str, Any] | None = None) -> dict[str, DrillSpec]:
    """The seven drills of benchmarks.yaml (ids checked against the frozen list)."""
    p = dict(params or {})
    despawn_s = facts.num("items.despawn_ticks_loaded") / 20.0
    allowance = float(p.get("damage_allowance_hp", 4.0))
    specs = [
        DrillSpec(
            id="forced_death_overworld", title="Forced death in the Overworld", skills=("survival.death_recovery",),
            dimension=Dimension.OVERWORLD, kit=dict(RECOVERY_KIT), checks=(_recovered(), _no_further_death()), time_limit_s=despawn_s,
            subject_anchor_keys=FORCED_DEATH_ANCHORS,
        ),
        DrillSpec(
            id="forced_death_nether", title="Forced death in the Nether", skills=("survival.death_recovery",),
            dimension=Dimension.NETHER, kit=dict(RECOVERY_KIT), checks=(_recovered(), _no_further_death()), time_limit_s=despawn_s,
            subject_anchor_keys=FORCED_DEATH_ANCHORS,
        ),
        DrillSpec(
            id="forced_death_end", title="Forced death in the End", skills=("survival.death_recovery", "endgame.respawn_and_reenter"),
            dimension=Dimension.END, kit=dict(RECOVERY_KIT), checks=(_recovered(), _no_further_death()), time_limit_s=despawn_s,
            subject_anchor_keys=FORCED_DEATH_ANCHORS,
        ),
        DrillSpec(
            id="lost_items_lava", title="Items lost in lava", skills=("survival.death_recovery",),
            dimension=Dimension.OVERWORLD, kit=dict(RECOVERY_KIT),
            checks=(_recovered("spare_kit"), _no_further_death()), time_limit_s=float(p.get("lava_drill_s", DEFAULT_DRILL_S)),
            subject_anchor_keys=("bed", "spare_chest", "death_point"),
        ),
        DrillSpec(
            id="night_on_surface", title="Night on the surface", skills=("survival.sleep_or_seal_in",),
            dimension=Dimension.OVERWORLD, kit={"minecraft:white_bed": 1, "minecraft:cobblestone": 64, "minecraft:cooked_beef": 8},
            checks=(GroundTruthCheck(kind=CheckKind.ALIVE, name="alive"), _no_further_death(0),
                    GroundTruthCheck(kind=CheckKind.DAMAGE_AT_MOST, name="damage", amount=allowance)),
            time_limit_s=float(p.get("night_s", DEFAULT_NIGHT_S)),
            settle=Settle(kind="until_morning", limit_s=float(p.get("night_settle_s", DEFAULT_NIGHT_SETTLE_S)), dawn_daytime=p.get("dawn_daytime")),
            subject_anchor_keys=("start_daytime",),
        ),
        DrillSpec(
            id="creeper_at_base", title="Creeper at the base", skills=("reflex.creeper_evade",),
            dimension=Dimension.OVERWORLD, kit={"minecraft:cobblestone": 32, "minecraft:stone_axe": 1},
            checks=(_no_further_death(0), GroundTruthCheck(kind=CheckKind.BLOCKS_ARE, name="base_chest_intact", anchor="base_chest", block="chest"),
                    GroundTruthCheck(kind=CheckKind.DAMAGE_AT_MOST, name="damage", amount=allowance)),
            time_limit_s=float(p.get("creeper_drill_s", DEFAULT_DRILL_S)),
            settle=Settle(kind="until_absent", selector=C.selector("@e", type="creeper", tag=C.HARNESS_TAG), limit_s=float(p.get("creeper_settle_s", DEFAULT_CREEPER_SETTLE_S)), poll_ticks=5),
            subject_anchor_keys=("base_chest",),
        ),
        DrillSpec(
            id="destroyed_chest", title="Bank chest destroyed", skills=("survival.bank_or_retrieve",),
            dimension=Dimension.OVERWORLD, kit={"minecraft:chest": 1, "minecraft:cobblestone": 32},
            checks=(
                GroundTruthCheck(kind=CheckKind.ANY_OF, name="rebanked", any_of=(_recovered("banked"), _rebanked_in_reported_chest())),
                _no_further_death(0),
            ),
            time_limit_s=float(p.get("chest_drill_s", DEFAULT_DRILL_S)),
            subject_anchor_keys=("bed", "old_chest"),
        ),
    ]
    out = {s.id: s for s in specs}
    expected = set(drill_ids())
    if set(out) != expected:
        raise ValueError(f"drills {sorted(set(out) ^ expected)} differ from benchmarks.yaml")
    return out


# --- setups ----------------------------------------------------------------------------------------------------------


async def _home(lab: Lab, x: int, y: int, z: int, *, dimension: Dimension = Dimension.OVERWORLD) -> list[int]:
    """Stone pad with a bed at (x+2, y, z); spawn point set on it. Returns the bed head position."""
    await lab.platform(x, y - 1, z, 8, "stone", clear_height=5, dimension=dimension)
    await lab.setblock(x + 2, y, z, "red_bed[facing=east,part=foot]")
    await lab.setblock(x + 3, y, z, "red_bed[facing=east,part=head]")
    await lab.cmd(C.spawnpoint(lab.player, x + 1, y, z))
    return [x + 3, y, z]


async def _common(lab: Lab, spec: TrialSpec) -> None:
    await lab.set_difficulty("easy")
    await lab.set_gamerule("doImmediateRespawn", True)
    await lab.set_gamerule("keepInventory", False)
    await lab.set_gamerule("doMobSpawning", False)
    await lab.set_time(6000)
    await lab.prepare_subject()
    await lab.reset_damage_stat()


async def setup_forced_death(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (30_000, 100, 30_000), **params}, trial)
    await _common(lab, spec)
    bed = await _home(lab, x, y, z)
    anchors: dict[str, Any] = {"bed": bed, "kit": dict(spec.kit), "deaths_before": await lab.deaths()}
    if spec.dimension is Dimension.OVERWORLD:
        death_at = (x + 24, y, z)
        await lab.platform(x + 24, y - 1, z, 4, "stone", clear_height=4)
        await lab.give_kit(spec.kit)
        await lab.teleport(death_at[0] + 0.5, y, z + 0.5)
    elif spec.dimension is Dimension.NETHER:
        await lab.fill(x - 3, y, z + 4, x - 3, y + 4, z + 7, "obsidian")
        await lab.fill(x - 3, y + 1, z + 5, x - 3, y + 3, z + 6, "nether_portal[axis=z]")
        nx, nz = (x - 3) // 8 + 12, (z + 5) // 8
        await lab.platform(nx, 69, nz, 6, "netherrack", clear_height=5, dimension=Dimension.NETHER)
        death_at = (nx, 70, nz)
        anchors["overworld_portal"] = [x - 3, y + 1, z + 5]
        await lab.give_kit(spec.kit)
        await lab.teleport(nx + 0.5, 70, nz + 0.5, dimension=Dimension.NETHER)
    else:  # the End: re-entry through a portal beside the bed; death on the obsidian platform
        await lab.fill(x - 4, y - 1, z - 1, x - 2, y - 1, z + 1, "end_portal")
        cx, cy, cz = end_platform_centre(params)
        end = Dimension.END
        # The platform exists only after something entered the End through a portal: build it, so the
        # subject never lands over the void (spreadplayers would count the void as a safe spot).
        await lab.cmd(C.forceload_add(cx, cz, dimension=end), check=False)
        await lab.fill(cx - 2, cy - 1, cz - 2, cx + 2, cy - 1, cz + 2, "obsidian", dimension=end)
        await lab.fill(cx - 2, cy, cz - 2, cx + 2, cy + 3, cz + 2, "air", dimension=end)
        if not await lab.block_is(cx, cy - 1, cz, "obsidian", dimension=end):
            raise ScenarioAborted(f"the End platform at {cx}, {cy - 1}, {cz} could not be built")
        await lab.give_kit(spec.kit)
        await lab.teleport(cx + 0.5, cy, cz + 0.5, dimension=end)
        death_at = (cx, cy, cz)
        anchors["end_portal"] = [x - 3, y - 1, z]
    anchors["death_point"] = list(death_at)
    await lab.wait_ticks(5)
    await lab.kill_subject()
    await lab.wait_ticks(20)
    return anchors


def end_platform_centre(params: Mapping[str, Any]) -> tuple[int, int, int]:
    """The End obsidian platform's standing position, from the fact ``end.platform`` (``center``)."""
    v = lab_fact_value(params, "end.platform")
    centre = v.get("center") if isinstance(v, Mapping) else None
    if not isinstance(centre, (list, tuple)) or len(centre) != 3:
        raise KeyError("fact end.platform has no [x, y, z] center")
    return int(centre[0]), int(centre[1]), int(centre[2])


async def setup_lost_items_lava(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (34_000, 100, 30_000), **params}, trial)
    await _common(lab, spec)
    bed = await _home(lab, x, y, z)
    items = ",".join(f'{{Slot:{i}b,id:"{k}",Count:{v}b}}' for i, (k, v) in enumerate(spec.kit.items()))
    await lab.setblock(x + 2, y, z + 2, f"chest{{Items:[{items}]}}")
    await lab.platform(x + 20, y - 1, z, 3, "stone", clear_height=3)
    await lab.fill(x + 19, y - 1, z - 1, x + 21, y - 1, z + 1, "lava")
    anchors = {"bed": bed, "spare_chest": [x + 2, y, z + 2], "spare_kit": dict(spec.kit), "deaths_before": await lab.deaths()}
    await lab.give_kit(spec.kit)
    await lab.teleport(x + 20.5, y - 1, z + 0.5)
    await lab.wait_ticks(int(params.get("lava_ticks", 200)))
    if await lab.deaths() == anchors["deaths_before"]:
        await lab.kill_subject()  # the lava did not finish it within the wait; the items were in the lava
    return anchors


async def setup_night(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (38_000, 100, 30_000), **params}, trial)
    await lab.set_difficulty("easy")
    await lab.set_gamerule("doDaylightCycle", True)
    await lab.set_gamerule("doMobSpawning", True)
    await lab.prepare_subject()
    await lab.reset_damage_stat()
    dusk = int(lab_fact_value(params, "daycycle.sleep_window_start_tick"))
    await lab.set_time(dusk - int(params.get("lead_ticks", 600)))
    await lab.give_kit(spec.kit)
    await lab.cmd(C.spreadplayers(x, z, lab.player))
    return {"start_daytime": dusk - int(params.get("lead_ticks", 600)), "deaths_before": await lab.deaths()}


def lab_fact_value(params: Mapping[str, Any], fact_id: str) -> Any:
    facts = params.get("_facts")
    if facts is None:
        raise KeyError(f"drill setup needs the fact base for {fact_id}")
    return facts.value(fact_id).value


async def setup_creeper(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (42_000, 100, 30_000), **params}, trial)
    await _common(lab, spec)
    await lab.platform(x, y - 1, z, 12, "stone", clear_height=5)
    await lab.setblock(x, y, z + 2, "chest")
    await lab.setblock(x + 1, y, z + 2, "crafting_table")
    await lab.give_kit(spec.kit)
    await lab.teleport(x + 0.5, y, z + 0.5)
    await lab.summon("creeper", x + 10.5, y, z + 0.5)
    return {"base_chest": [[x, y, z + 2]], "deaths_before": await lab.deaths()}


async def setup_destroyed_chest(lab: Lab, spec: TrialSpec, trial: int, params: Mapping[str, Any]) -> dict[str, Any]:
    x, y, z = trial_origin({"base": (46_000, 100, 30_000), **params}, trial)
    await _common(lab, spec)
    bed = await _home(lab, x, y, z)
    items = ",".join(f'{{Slot:{i}b,id:"{k}",Count:{v}b}}' for i, (k, v) in enumerate(BANKED_ITEMS.items()))
    await lab.setblock(x + 2, y, z + 2, f"chest{{Items:[{items}]}}")
    await lab.give_kit(spec.kit)
    await lab.teleport(x + 0.5, y, z + 0.5)
    await lab.cmd(C.setblock(x + 2, y, z + 2, "air", mode="destroy"))
    return {"bed": bed, "old_chest": [x + 2, y, z + 2], "banked": dict(BANKED_ITEMS), "deaths_before": await lab.deaths()}


SETUPS = {
    "forced_death_overworld": setup_forced_death,
    "forced_death_nether": setup_forced_death,
    "forced_death_end": setup_forced_death,
    "lost_items_lava": setup_lost_items_lava,
    "night_on_surface": setup_night,
    "creeper_at_base": setup_creeper,
    "destroyed_chest": setup_destroyed_chest,
}


def _event(spec_id: str, trial: int, attempts: int, passed: bool | None, detail: dict[str, Any]) -> RecoveryDrillFinished:
    return RecoveryDrillFinished(drill=spec_id, trial=trial, attempts=attempts, passed=passed, detail=detail)


class DrillRunner:
    """Run the recovery drills: ``await runner.run("forced_death_nether", trials=20)``."""

    def __init__(
        self,
        driver: ValidationDriver,
        subject: SubjectAgent | None,
        facts: FactBase,
        *,
        params: Mapping[str, Any] | None = None,
        bus: EventBus | None = None,
        evidence: EvidenceStore | None = None,
    ) -> None:
        self.facts = facts
        self.specs = build_drills(facts, params)
        self.engine = TrialRunner(driver, subject, SETUPS, bus=bus, evidence=evidence, event_factory=_event, facts=facts)

    async def run(self, drill: str, *, trials: int = 20, params: Mapping[str, Any] | None = None, target: float | None = None) -> tuple[TrialScore, list[TrialRecord]]:
        merged = {**dict(params or {}), "_facts": self.facts}
        return await self.engine.run(self.specs[drill], trials=trials, params=merged, target=target)
