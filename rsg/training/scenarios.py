"""Practice-scenario specs for Track B training, and the scenario control interface.

Each :class:`PracticeScenarioSpec` names one rsg-practice scenario (the ids of
``docs/PRACTICE_MOD.md`` and the mod's ``rsg_practice/scenarios.json``), the playbook phase it trains, the skills whose motor behaviour it
exercises (names from ``docs/MODULES.md``), the run segments its data counts toward (for
:class:`~rsg.training.episodes.SegmentWeights`), the equivalent SimBody scenario when one
exists (M09), the validation facts its records inform, and an episode budget. Budgets are
training hyper-parameters in seconds of game time, converted with ``rsg.core.units``.

Scenario setup and scoring belong to the mod (``scenario.start`` / ``scenario-record@1``).
:class:`ScenarioControl` is the interface; :class:`PracticeScenarioControl` implements it
over any :class:`~rsg.training.label_source.OracleSession` and needs ``Channel.COMMANDS``
(the mod changes the world). The scenario record is privileged scoring data: it grades an
episode and is never a student input.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Mapping, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.knowledge import PhaseId
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter
from rsg.core.units import seconds_to_ticks

from .episodes import SegmentTag
from .label_source import OracleSession, raise_for_oracle_error

COMPONENT = "training.scenarios"

SKILL_NAMESPACES: frozenset[str] = frozenset({"motor", "reflex", "survival", "overworld", "portal", "nether", "endgame"})
_SKILL_RE = re.compile(r"^[a-z]+\.[a-z0-9_]+$")

SIM_SCENARIOS: frozenset[str] = frozenset(
    {
        "dusk_on_surface",
        "creeper_at_base",
        "lava_pool_portal_site",
        "booth_barter_site",
        "spawner_bunker_site",
        "stronghold_dig_site",
        "stronghold_portal_room",
        "end_arrival_gap",
        "end_arrival_buried",
        "perched_dragon",
        "death_in_nether_items",
        "death_in_lava",
        "destroyed_chest",
    }
)
"""The M09 SimBody scenario library (docs/MODULES.md)."""


class PracticeScenarioSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # rsg-practice scenario id
    phase: PhaseId
    title: str
    skills: tuple[str, ...]
    segments: tuple[SegmentTag, ...]
    set_piece: bool = False
    sim_scenario: str | None = None
    fact_ids: tuple[str, ...] = ()
    episode_seconds: float = Field(default=120.0, gt=0)  # training episode budget (game time)
    weight: float = Field(default=1.0, ge=0)  # curriculum sampling weight

    @field_validator("skills")
    @classmethod
    def _skills(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if not v:
            raise ValueError("a practice scenario trains at least one skill")
        for s in v:
            if not _SKILL_RE.match(s) or s.split(".", 1)[0] not in SKILL_NAMESPACES:
                raise ValueError(f"skill {s!r} must be '<namespace>.<name>' with a namespace in {sorted(SKILL_NAMESPACES)}")
        return v

    @field_validator("fact_ids")
    @classmethod
    def _facts(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for f in v:
            if not re.fullmatch(r"V\d{2}", f):
                raise ValueError(f"validation fact id {f!r} must look like V01..V21")
        return v

    @field_validator("sim_scenario")
    @classmethod
    def _sim(cls, v: str | None) -> str | None:
        if v is not None and v not in SIM_SCENARIOS:
            raise ValueError(f"unknown SimBody scenario {v!r}")
        return v

    @property
    def episode_ticks(self) -> int:
        return seconds_to_ticks(self.episode_seconds)


def _s(id: str, phase: PhaseId, title: str, skills: tuple[str, ...], segments: tuple[SegmentTag, ...], **kw: Any) -> PracticeScenarioSpec:
    return PracticeScenarioSpec(id=id, phase=phase, title=title, skills=skills, segments=segments, **kw)


O, P, N, B, F = SegmentTag.OVERWORLD, SegmentTag.PORTAL, SegmentTag.NETHER_TRAVEL, SegmentTag.BASTION, SegmentTag.FORTRESS
E, S, END, SV, G = SegmentTag.EYE_MEASUREMENT, SegmentTag.STRONGHOLD, SegmentTag.END, SegmentTag.SURVIVAL, SegmentTag.GUI

PRACTICE_SCENARIOS: tuple[PracticeScenarioSpec, ...] = (
    _s("spawn.structureless", PhaseId.OVERWORLD_KIT, "Structureless spawn: wood, stone, iron, kit",
       ("overworld.spawn_survey", "overworld.craft_kit", "overworld.staircase_down"), (O, G), episode_seconds=600.0),
    _s("spawn.village_golem", PhaseId.OVERWORLD_KIT, "Village loot and golem from a pillar",
       ("overworld.spawn_survey", "overworld.loot_village"), (O, G), episode_seconds=300.0),
    _s("spawn.shipwreck_treasure", PhaseId.OVERWORLD_KIT, "Shipwreck and buried treasure",
       ("overworld.loot_shipwreck", "overworld.buried_treasure"), (O, G), episode_seconds=300.0),
    _s("spawn.ruined_portal", PhaseId.OVERWORLD_KIT, "Ruined portal look", ("overworld.ruined_portal_look",), (O, G), episode_seconds=120.0),
    _s("portal.lava_pool_cast", PhaseId.PORTAL, "Bucket portal at a lava pool",
       ("portal.prepare_pool", "portal.cast", "portal.light"), (P,), set_piece=True, sim_scenario="lava_pool_portal_site",
       fact_ids=("V01",), episode_seconds=240.0, weight=2.0),
    _s("portal.cave_lava_cast", PhaseId.PORTAL, "Bucket portal at cave lava, Y 10 or below (route portal.cave_lava)",
       ("portal.find_lava", "portal.prepare_pool", "portal.cast", "portal.light"), (P,), set_piece=True,
       sim_scenario="lava_pool_portal_site", fact_ids=("V01",), episode_seconds=300.0, weight=1.5),
    _s("nether.arrival", PhaseId.NETHER_SEARCH, "Nether arrival and portal walling", ("nether.arrival", "nether.gold_boots"), (N,), episode_seconds=120.0),
    _s("nether.structure_search", PhaseId.NETHER_SEARCH, "Gold boots on, then reach a bastion or fortress from pixels",
       ("nether.gold_boots", "nether.structure_search", "nether.travel", "nether.search_step_out"), (N, B, F),
       fact_ids=("V09", "V10"), episode_seconds=900.0, weight=2.0),
    _s("bastion.bridge", PhaseId.PEARLS, "Bridge bastion chalice gold", ("nether.bastion_classify", "nether.bridge_chalice"), (B,),
       episode_seconds=300.0, weight=2.0),
    _s("bastion.housing", PhaseId.PEARLS, "Housing bastion reachable gold", ("nether.bastion_classify", "nether.reachable_gold"), (B,),
       episode_seconds=300.0, weight=2.0),
    _s("bastion.stables", PhaseId.PEARLS, "Stables bastion: classify and leave", ("nether.bastion_classify",), (B,), episode_seconds=90.0),
    _s("bastion.treasure", PhaseId.PEARLS, "Treasure bastion reachable gold", ("nether.bastion_classify", "nether.reachable_gold"), (B,),
       episode_seconds=300.0, weight=2.0),
    _s("pearls.barter_booth", PhaseId.PEARLS, "Booth barter", ("nether.booth_barter",), (B, G), set_piece=True,
       sim_scenario="booth_barter_site", fact_ids=("V12",), episode_seconds=600.0, weight=2.0),
    _s("pearls.warped_enderman_cell", PhaseId.PEARLS, "Warped-forest enderman cell hunt", ("nether.enderman_cell_hunt",), (N,),
       episode_seconds=600.0),
    _s("fortress.blaze_bunker", PhaseId.FORTRESS, "Spawner bunker blaze rods", ("nether.fortress_approach", "nether.spawner_bunker"), (F,),
       set_piece=True, sim_scenario="spawner_bunker_site", fact_ids=("V03", "V04", "V17"), episode_seconds=600.0, weight=2.0),
    _s("fortress.blaze_bunker_fire_res", PhaseId.FORTRESS, "Spawner bunker with fire resistance",
       ("nether.fortress_approach", "nether.spawner_bunker"), (F,), set_piece=True, sim_scenario="spawner_bunker_site",
       fact_ids=("V03", "V04", "V17"), episode_seconds=600.0, weight=2.0),
    _s("exit.eye_triangulation", PhaseId.EXIT_LOCATE, "Two-throw triangulation with sinking-eye confirmation",
       ("endgame.throw_and_align", "endgame.triangulate"), (E,), set_piece=True, sim_scenario="stronghold_dig_site",
       fact_ids=("V11",), episode_seconds=600.0, weight=2.0),
    _s("stronghold.entry", PhaseId.STRONGHOLD, "Dig to the stronghold and search", ("endgame.dig_to_stronghold", "endgame.stronghold_dfs"),
       (S,), fact_ids=("V16",), episode_seconds=600.0),
    _s("stronghold.portal_room", PhaseId.STRONGHOLD, "Portal room order", ("endgame.portal_room", "endgame.fill_frames_but_one"), (S, G),
       sim_scenario="stronghold_portal_room", episode_seconds=240.0),
    _s("end.arrival", PhaseId.END_ARRIVAL, "End arrival: walk, bridge or staircase west",
       ("endgame.end_arrival", "endgame.end_bridge_west", "endgame.end_staircase_west"), (END,), sim_scenario="end_arrival_gap",
       episode_seconds=180.0, weight=2.0),
    _s("end.crystals_intact", PhaseId.DRAGON, "Shoot all crystals", ("endgame.shoot_crystals", "endgame.caged_crystal"), (END,),
       episode_seconds=600.0, weight=2.0),
    _s("end.dragon_perch", PhaseId.DRAGON, "Sitting-dragon fight", ("endgame.first_perch_watch", "endgame.perch_melee"), (END,),
       set_piece=True, sim_scenario="perched_dragon", fact_ids=("V05", "V06"), episode_seconds=600.0, weight=2.0),
    _s("recovery.death", PhaseId.OVERWORLD_KIT, "Death recovery corpse run", ("survival.death_recovery",), (SV, G), episode_seconds=300.0),
    _s("survival.night_shelter", PhaseId.OVERWORLD_KIT, "Sleep or seal in at dusk", ("survival.sleep_or_seal_in", "survival.seal_in"), (SV,),
       sim_scenario="dusk_on_surface", episode_seconds=600.0),
    _s("survival.creeper_ambush", PhaseId.OVERWORLD_KIT, "Creeper behind the player", ("reflex.creeper_evade",), (SV,),
       sim_scenario="creeper_at_base", episode_seconds=30.0),
)

SCENARIOS_BY_ID: dict[str, PracticeScenarioSpec] = {s.id: s for s in PRACTICE_SCENARIOS}


def scenario(scenario_id: str) -> PracticeScenarioSpec:
    try:
        return SCENARIOS_BY_ID[scenario_id]
    except KeyError as exc:
        raise KeyError(f"unknown practice scenario {scenario_id!r}") from exc


def scenarios_for_skill(skill: str) -> list[PracticeScenarioSpec]:
    return [s for s in PRACTICE_SCENARIOS if skill in s.skills]


def curriculum_weights(specs: tuple[PracticeScenarioSpec, ...] = PRACTICE_SCENARIOS) -> dict[str, float]:
    """Normalised sampling weights over scenarios (by ``weight``)."""
    total = sum(s.weight for s in specs)
    if total <= 0:
        raise ValueError("scenario weights sum to zero")
    return {s.id: s.weight / total for s in specs}


# --- scenario control ----------------------------------------------------------------------------------


class ScenarioCriterion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: str
    met: bool = False
    met_at_tick: int | None = None


class ScenarioRecord(BaseModel):
    """``rsg-practice/scenario-record@1`` (fields the trainer uses; others ignored)."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    schema_id: str = Field(default="rsg-practice/scenario-record@1", alias="schema")
    run_id: str
    scenario: str
    phase: str | None = None
    variant: int = 0
    kit: str | None = None
    outcome: Literal["success", "failure", "timeout", "aborted"] | None = None
    start_server_tick: int | None = None
    duration_ticks: int | None = None
    success: tuple[ScenarioCriterion, ...] = ()
    fail: tuple[ScenarioCriterion, ...] = ()
    stats: dict[str, Any] = Field(default_factory=dict)
    fact_ids: tuple[str, ...] = ()

    @property
    def finished(self) -> bool:
        return self.outcome is not None


@runtime_checkable
class ScenarioControl(Protocol):
    async def start(self, scenario_id: str, *, variant: int = 0, kit: str | None = None, params: Mapping[str, Any] | None = None) -> ScenarioRecord: ...

    async def status(self) -> ScenarioRecord | None: ...

    async def stop(self, reason: str | None = None) -> ScenarioRecord: ...


class PracticeScenarioControl(PrivilegedAdapter):
    """:class:`ScenarioControl` over the mod's ``scenario.*`` ops (needs ``Channel.COMMANDS``)."""

    REQUIRED_CHANNELS = (Channel.COMMANDS,)

    def __init__(self, session: OracleSession, *tokens: CapabilityToken) -> None:
        super().__init__(*tokens)
        self._session = session

    async def _call(self, op: str, args: Mapping[str, Any] | None) -> Any:
        try:
            return await self._session.call(op, dict(args or {}))
        except Exception as exc:  # noqa: BLE001
            raise_for_oracle_error(exc, COMPONENT, op)

    async def start(self, scenario_id: str, *, variant: int = 0, kit: str | None = None, params: Mapping[str, Any] | None = None) -> ScenarioRecord:
        scenario(scenario_id)  # refuse ids we have no spec for
        args: dict[str, Any] = {"id": scenario_id, "variant": variant, "wait_setup": True}
        if kit is not None:
            args["kit"] = kit
        if params:
            args["params"] = dict(params)
        return ScenarioRecord.model_validate(await self._call("scenario.start", args))

    async def status(self) -> ScenarioRecord | None:
        raw = await self._call("scenario.status", None)
        return None if raw is None else ScenarioRecord.model_validate(raw)

    async def stop(self, reason: str | None = None) -> ScenarioRecord:
        return ScenarioRecord.model_validate(await self._call("scenario.stop", {"reason": reason} if reason else None))
