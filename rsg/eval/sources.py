"""Pluggable ground-truth sources (``OracleSource``) for scoring.

Scoring code (verify-run, the bastion-finder field test, set-piece / scenario scoring)
never reads a world directly. It asks an :class:`OracleSource` for typed *truth* records:

====================  ===========================================  ==========================
Implementation         Where the truth comes from                   Modes / roles
====================  ===========================================  ==========================
``WorldFileOracle``    level.dat, player data, advancements,        EVAL_POSTRUN evaluator,
(rsg.eval.oracle)      stats, region-file structure starts (nbtlib) VALIDATION validator
``PracticeOracle-``    the rsg-practice Fabric mod's oracle socket  VALIDATION, TEACHER,
``Source`` (here)      (``state.*`` / ``scenario.status`` ops)      TRAINING (never ruleset)
fixtures               in-memory truth for tests                    tests only
====================  ===========================================  ==========================

The practice-mod client itself (NDJSON over loopback, hello/auth, pushes) belongs to the
practice_client module. :class:`PracticeOracleSource` only needs an object with an
``async call(op, **args)`` method (:class:`PracticeOracleCaller`), so the real client
plugs in without this package importing it, and tests drive it with a fake.

Every source declares the :class:`OracleFeature` set it supports. Asking for anything
else raises :class:`~rsg.eval.errors.OracleFeatureUnavailable` (an ``Unavailable``),
never a fabricated value. Unknown fields are ``None``.
"""

import math
from enum import StrEnum
from typing import Any, Iterable, Mapping, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import Availability, HealthReport
from rsg.core.errors import NotConfigured
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter, verify_token
from rsg.core.units import ChunkPos, Dimension, Vec3, chunk_coord

from .errors import OracleFeatureUnavailable

Triple = tuple[float, float, float]

CHUNK_BLOCKS: int = ChunkPos(1, 0).origin_block()[0]
"""Width of a chunk in blocks, derived from :mod:`rsg.core.units` (core has no named
constant yet; see the core change request in docs/modules/eval.md)."""


class OracleOrigin(StrEnum):
    WORLD_FILES = "world_files"
    PRACTICE_MOD = "practice_mod"
    FIXTURE = "fixture"


class OracleFeature(StrEnum):
    WORLD = "world"  # seed, difficulty, rules, dragon fight
    PLAYER = "player"
    ADVANCEMENTS = "advancements"
    STATS = "stats"
    STRUCTURES = "structures"
    EYE_TARGET = "eye_target"
    DRAGON = "dragon"
    SCENARIO = "scenario"


class StructureKind(StrEnum):
    """Structure start ids as written in 1.16.1 chunk NBT (``Structures.Starts`` keys)."""

    BASTION = "bastion_remnant"
    FORTRESS = "fortress"
    STRONGHOLD = "stronghold"
    RUINED_PORTAL = "ruined_portal"
    VILLAGE = "village"
    SHIPWRECK = "shipwreck"
    BURIED_TREASURE = "buried_treasure"
    DESERT_PYRAMID = "desert_pyramid"


class BastionType(StrEnum):
    """Bastion types; the values equal the ``bastion.types`` fact plus ``unknown``."""

    BRIDGE = "bridge"
    HOUSING = "housing"
    STABLES = "stables"
    TREASURE = "treasure"
    UNKNOWN = "unknown"


BASTION_TEMPLATE_PREFIXES: tuple[tuple[str, BastionType], ...] = (
    ("bastion/bridge/", BastionType.BRIDGE),
    ("bastion/units/", BastionType.HOUSING),
    ("bastion/hoglin_stable/", BastionType.STABLES),
    ("bastion/treasure/", BastionType.TREASURE),
)
"""Start-piece template prefixes (1.16.1 data pack paths; same rule as the practice mod)."""


def bastion_type_from_template(template: str | None) -> BastionType:
    """Classify a bastion by its start-piece template id (``minecraft:bastion/units/...``)."""
    if not template:
        return BastionType.UNKNOWN
    path = template.split(":", 1)[-1]
    for prefix, btype in BASTION_TEMPLATE_PREFIXES:
        if path.startswith(prefix):
            return btype
    return BastionType.UNKNOWN


def normalize_structure_kind(raw: str) -> str:
    """``"minecraft:Fortress"`` -> ``"fortress"`` (namespace stripped, lower case)."""
    return raw.split(":", 1)[-1].strip().lower()


def normalize_dimension(raw: str | int | None) -> Dimension | None:
    """Accept 1.16 namespaced ids, legacy integer ids (-1 / 0 / 1) and short names."""
    if raw is None:
        return None
    if isinstance(raw, int) or (isinstance(raw, str) and raw.lstrip("-").isdigit()):
        return {0: Dimension.OVERWORLD, -1: Dimension.NETHER, 1: Dimension.END}.get(int(raw))
    s = str(raw).strip().lower()
    if ":" not in s:
        s = "minecraft:" + s
    try:
        return Dimension(s)
    except ValueError:
        return None


# --- truth records ------------------------------------------------------------------------------------


class BoundingBox(BaseModel):
    """Inclusive block bounds, as in structure ``BB`` int arrays."""

    model_config = ConfigDict(frozen=True)

    min_x: int
    min_y: int
    min_z: int
    max_x: int
    max_y: int
    max_z: int

    @classmethod
    def from_seq(cls, values: Sequence[int]) -> "BoundingBox":
        if len(values) != 6:
            raise ValueError(f"a bounding box needs 6 ints, got {len(values)}")
        x0, y0, z0, x1, y1, z1 = (int(v) for v in values)
        return cls(min_x=min(x0, x1), min_y=min(y0, y1), min_z=min(z0, z1), max_x=max(x0, x1), max_y=max(y0, y1), max_z=max(z0, z1))

    def center(self) -> Vec3:
        return Vec3((self.min_x + self.max_x + 1) / 2.0, (self.min_y + self.max_y + 1) / 2.0, (self.min_z + self.max_z + 1) / 2.0)

    def horizontal_distance_to(self, p: Vec3) -> float:
        """Horizontal distance from ``p`` to the nearest point of the box (0 inside)."""
        dx = max(self.min_x - p.x, 0.0, p.x - (self.max_x + 1))
        dz = max(self.min_z - p.z, 0.0, p.z - (self.max_z + 1))
        return math.hypot(dx, dz)

    def union(self, other: "BoundingBox") -> "BoundingBox":
        return BoundingBox(
            min_x=min(self.min_x, other.min_x),
            min_y=min(self.min_y, other.min_y),
            min_z=min(self.min_z, other.min_z),
            max_x=max(self.max_x, other.max_x),
            max_y=max(self.max_y, other.max_y),
            max_z=max(self.max_z, other.max_z),
        )


class StructureTruth(BaseModel):
    """One generated structure start."""

    model_config = ConfigDict(frozen=True)

    kind: str  # normalized start id (StructureKind value for the ones we score)
    dimension: Dimension
    chunk: tuple[int, int]
    bounds: BoundingBox | None = None
    bastion_type: BastionType | None = None
    start_template: str | None = None
    portal_room: BoundingBox | None = None
    starter_staircase_chunk: tuple[int, int] | None = None
    origin: OracleOrigin

    def anchor(self) -> Vec3:
        """Where bearings are scored to: the bounds centre, else the start chunk centre."""
        if self.bounds is not None:
            return self.bounds.center()
        return ChunkPos(*self.chunk).eye_target()  # the chunk centre (8, 8); y is not used for bearings

    def horizontal_distance(self, p: Vec3) -> float:
        """Distance from ``p`` to the structure (nearest bounds point, else the anchor)."""
        if self.bounds is not None:
            return self.bounds.horizontal_distance_to(p)
        a = self.anchor()
        return math.hypot(a.x - p.x, a.z - p.z)


class StructureQuery(BaseModel):
    model_config = ConfigDict(frozen=True)

    kinds: tuple[str, ...]
    dimension: Dimension
    center: Triple | None = None
    radius_blocks: float | None = Field(default=None, gt=0)
    max_results: int | None = Field(default=None, gt=0)

    def center_vec(self) -> Vec3 | None:
        return None if self.center is None else Vec3(*self.center)


def filter_structures(structures: Iterable[StructureTruth], query: StructureQuery) -> list[StructureTruth]:
    """Apply a query (kind, dimension, radius, nearest first, cap) to a structure list."""
    kinds = {normalize_structure_kind(k) for k in query.kinds}
    centre = query.center_vec()
    hits = [s for s in structures if s.dimension is query.dimension and (not kinds or s.kind in kinds)]
    if centre is not None:
        if query.radius_blocks is not None:
            hits = [s for s in hits if s.horizontal_distance(centre) <= query.radius_blocks]
        hits.sort(key=lambda s: (s.horizontal_distance(centre), s.chunk))
    else:
        hits.sort(key=lambda s: s.chunk)
    if query.max_results is not None:
        hits = hits[: query.max_results]
    return hits


class StructureCoverage(BaseModel):
    """Whether a source's structure list is complete for an area.

    Absence of a structure is evidence only when every chunk that could hold its start
    was generated at least to the ``structure_starts`` status (world files) or the source
    enumerates structures from the generator (practice mod ``structures.locate``, fixtures).
    """

    model_config = ConfigDict(frozen=True)

    dimension: Dimension
    center: Triple
    radius_blocks: float
    complete: bool
    chunks_required: int | None = None  # None: the source is exhaustive by construction
    chunks_present: int | None = None
    missing_sample: tuple[tuple[int, int], ...] = ()
    detail: str = ""


def chunks_in_disc(center: Triple, radius_blocks: float) -> list[tuple[int, int]]:
    """Every chunk whose square comes within ``radius_blocks`` (horizontally) of ``center``."""
    cx, cz = center[0], center[2]
    out = []
    for x in range(chunk_coord(cx - radius_blocks), chunk_coord(cx + radius_blocks) + 1):
        for z in range(chunk_coord(cz - radius_blocks), chunk_coord(cz + radius_blocks) + 1):
            x0, z0 = ChunkPos(x, z).origin_block()
            dx = max(x0 - cx, 0.0, cx - (x0 + CHUNK_BLOCKS))
            dz = max(z0 - cz, 0.0, cz - (z0 + CHUNK_BLOCKS))
            if math.hypot(dx, dz) <= radius_blocks:
                out.append((x, z))
    return out


class WorldTruth(BaseModel):
    """World-level ground truth (level.dat or the mod's ``state.world``)."""

    model_config = ConfigDict(frozen=True)

    origin: OracleOrigin
    seed: int | None = None  # only with a SEED grant
    level_name: str | None = None
    version_name: str | None = None
    data_version: int | None = None
    generate_features: bool | None = None  # WorldGenSettings.generate_features
    bonus_chest: bool | None = None  # WorldGenSettings.bonus_chest
    overworld_generator_type: str | None = None  # minecraft:noise (default) | minecraft:flat | minecraft:debug
    overworld_generator_settings: str | None = None  # minecraft:overworld (default) | minecraft:amplified | ...
    large_biomes: bool | None = None  # overworld biome_source.large_biomes
    overworld_biome_source: str | None = None  # minecraft:vanilla_layered (default) | minecraft:fixed | ...
    difficulty: str | None = None  # peaceful | easy | normal | hard
    difficulty_locked: bool | None = None
    allow_commands: bool | None = None
    hardcore: bool | None = None
    game_type: str | None = None  # survival | creative | adventure | spectator
    time_ticks: int | None = None
    day_time: int | None = None
    game_rules: dict[str, str] = Field(default_factory=dict)
    dragon_killed: bool | None = None
    dragon_previously_killed: bool | None = None
    exit_portal: Triple | None = None
    practice_marker: bool | None = None  # rsg-practice world marker present (cannot certify)

    def game_rule_bool(self, name: str) -> bool | None:
        v = self.game_rules.get(name)
        if v is None:
            return None
        return str(v).strip().lower() == "true"


class InventoryEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    slot: int | None
    item: str
    count: int


class PlayerTruth(BaseModel):
    model_config = ConfigDict(frozen=True)

    origin: OracleOrigin
    uuid: str | None = None
    dimension: Dimension | None = None
    pos: Triple | None = None
    health: float | None = None
    food: int | None = None
    game_type: str | None = None
    spawn: Triple | None = None
    spawn_dimension: Dimension | None = None
    seen_credits: bool | None = None
    inventory: tuple[InventoryEntry, ...] = ()

    def count(self, item: str) -> int:
        item = item if ":" in item else f"minecraft:{item}"
        return sum(e.count for e in self.inventory if e.item == item)


class AdvancementTruth(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    done: bool
    criteria: dict[str, str] = Field(default_factory=dict)  # criterion -> "yyyy-MM-dd HH:mm:ss Z"


class StatsTruth(BaseModel):
    """Per-player statistics (``stats/<uuid>.json``): ``{category: {key: value}}``."""

    model_config = ConfigDict(frozen=True)

    origin: OracleOrigin
    values: dict[str, dict[str, int]] = Field(default_factory=dict)
    data_version: int | None = None

    def get(self, category: str, key: str) -> int | None:
        cat = category if ":" in category else f"minecraft:{category}"
        k = key if ":" in key else f"minecraft:{key}"
        return self.values.get(cat, {}).get(k)

    def custom(self, key: str) -> int | None:
        return self.get("minecraft:custom", key)


class EyeTargetTruth(BaseModel):
    model_config = ConfigDict(frozen=True)

    origin: OracleOrigin
    from_pos: Triple | None
    target: Triple | None
    chunk_offset: tuple[int, int] | None = None
    sinks: bool | None = None
    found: bool | None = None


class DragonTruth(BaseModel):
    model_config = ConfigDict(frozen=True)

    origin: OracleOrigin
    end_loaded: bool | None = None
    alive: bool | None = None
    phase: str | None = None
    health: float | None = None
    crystals_alive: int | None = None
    killed: bool | None = None
    exit_portal: Triple | None = None


class ScenarioOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    ABORTED = "aborted"


class ScenarioRecordTruth(BaseModel):
    """A practice-scenario record (``rsg-practice/scenario-record@1``)."""

    model_config = ConfigDict(frozen=True)

    origin: OracleOrigin
    run_id: str
    scenario: str
    phase: str | None = None
    variant: int | None = None
    kit: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    outcome: ScenarioOutcome | None = None  # None while running
    started_at: str | None = None
    start_server_tick: int | None = None
    duration_ticks: int | None = None
    duration_igt_ticks: int | None = None
    deaths: int | None = None
    damage_taken: float | None = None
    fact_ids: tuple[str, ...] = ()


# --- the interface -------------------------------------------------------------------------------------------


@runtime_checkable
class OracleSource(Protocol):
    """Ground truth for scoring. Methods for unsupported features raise ``OracleFeatureUnavailable``."""

    origin: OracleOrigin
    source_id: str

    def features(self) -> frozenset[OracleFeature]: ...

    def availability(self) -> HealthReport: ...

    async def world(self) -> WorldTruth: ...

    async def player(self) -> PlayerTruth | None: ...

    async def advancements(self) -> dict[str, AdvancementTruth]: ...

    async def stats(self) -> StatsTruth: ...

    async def structures(self, query: StructureQuery) -> list[StructureTruth]: ...

    async def structure_coverage(self, dimension: Dimension, center: Triple, radius_blocks: float) -> StructureCoverage: ...

    async def eye_target(self, from_pos: Triple | None = None) -> EyeTargetTruth: ...

    async def dragon(self) -> DragonTruth: ...

    async def scenario_record(self, run_id: str | None = None) -> ScenarioRecordTruth | None: ...


class BaseOracleSource:
    """Default implementation: every feature unavailable. Subclasses override what they support."""

    origin: OracleOrigin = OracleOrigin.FIXTURE
    source_id: str = "oracle"
    structures_exhaustive: bool = False
    """True when :meth:`structures` enumerates every structure from the generator (not
    only the ones in saved or loaded chunks), so absence within a query is ground truth."""

    def features(self) -> frozenset[OracleFeature]:
        return frozenset()

    def supports(self, feature: OracleFeature) -> bool:
        return feature in self.features()

    def _unavailable(self, feature: OracleFeature) -> OracleFeatureUnavailable:
        return OracleFeatureUnavailable(f"{self.source_id} ({self.origin.value}) does not provide {feature.value}")

    def availability(self) -> HealthReport:
        return HealthReport(component=f"eval.oracle.{self.origin.value}", availability=Availability.AVAILABLE, detail=self.source_id)

    async def world(self) -> WorldTruth:
        raise self._unavailable(OracleFeature.WORLD)

    async def player(self) -> PlayerTruth | None:
        raise self._unavailable(OracleFeature.PLAYER)

    async def advancements(self) -> dict[str, AdvancementTruth]:
        raise self._unavailable(OracleFeature.ADVANCEMENTS)

    async def stats(self) -> StatsTruth:
        raise self._unavailable(OracleFeature.STATS)

    async def structures(self, query: StructureQuery) -> list[StructureTruth]:
        raise self._unavailable(OracleFeature.STRUCTURES)

    async def structure_coverage(self, dimension: Dimension, center: Triple, radius_blocks: float) -> StructureCoverage:
        """Whether :meth:`structures` is complete around ``center``.

        Exhaustive sources answer ``complete=True``; any other source must override this
        (the default raises ``OracleFeatureUnavailable``, so absence is never taken as truth).
        """
        if not self.supports(OracleFeature.STRUCTURES):
            raise self._unavailable(OracleFeature.STRUCTURES)
        if self.structures_exhaustive:
            return StructureCoverage(dimension=dimension, center=center, radius_blocks=radius_blocks, complete=True, detail=f"{self.source_id} enumerates structures exhaustively")
        raise OracleFeatureUnavailable(f"{self.source_id} ({self.origin.value}) cannot show that its structure list is complete")

    async def eye_target(self, from_pos: Triple | None = None) -> EyeTargetTruth:
        raise self._unavailable(OracleFeature.EYE_TARGET)

    async def dragon(self) -> DragonTruth:
        raise self._unavailable(OracleFeature.DRAGON)

    async def scenario_record(self, run_id: str | None = None) -> ScenarioRecordTruth | None:
        raise self._unavailable(OracleFeature.SCENARIO)


# --- practice-mod adapter ----------------------------------------------------------------------------------------


@runtime_checkable
class PracticeOracleCaller(Protocol):
    """What the practice_client module's oracle client must provide (PROTOCOL.md section 13)."""

    async def call(self, op: str, **args: Any) -> Any: ...


_GAMEMODES = {"survival", "creative", "adventure", "spectator"}


def _triple(v: Any) -> Triple | None:
    if v is None:
        return None
    if isinstance(v, Mapping):
        try:
            return (float(v["x"]), float(v["y"]), float(v["z"]))
        except (KeyError, TypeError, ValueError):
            return None
    try:
        seq = list(v)
    except TypeError:
        return None
    if len(seq) != 3:
        return None
    try:
        return (float(seq[0]), float(seq[1]), float(seq[2]))
    except (TypeError, ValueError):
        return None


def _bbox(v: Any) -> BoundingBox | None:
    if v is None:
        return None
    try:
        return BoundingBox.from_seq(list(v))
    except (TypeError, ValueError):
        return None


def _opt_bool(v: Any) -> bool | None:
    return None if v is None else bool(v)


def practice_structure_from_json(d: Mapping[str, Any]) -> StructureTruth | None:
    """Convert a mod ``Structure`` object (PROTOCOL.md 6.1); ``None`` if its dimension is unknown."""
    dim = normalize_dimension(d.get("dimension"))
    chunk = d.get("chunk")
    if dim is None or chunk is None or len(chunk) != 2:
        return None
    kind = normalize_structure_kind(str(d.get("kind", "")))
    btype = None
    if kind == StructureKind.BASTION.value:
        raw_t = d.get("bastion_type")
        try:
            btype = BastionType(raw_t) if raw_t else bastion_type_from_template(d.get("start_template"))
        except ValueError:
            btype = BastionType.UNKNOWN
    stair = d.get("starter_staircase_chunk")
    return StructureTruth(
        kind=kind,
        dimension=dim,
        chunk=(int(chunk[0]), int(chunk[1])),
        bounds=_bbox(d.get("bounds")),
        bastion_type=btype,
        start_template=d.get("start_template"),
        portal_room=_bbox(d.get("portal_room")),
        starter_staircase_chunk=(int(stair[0]), int(stair[1])) if stair else None,
        origin=OracleOrigin.PRACTICE_MOD,
    )


def practice_world_from_json(d: Mapping[str, Any], *, include_seed: bool) -> WorldTruth:
    rules = {str(k): str(v).lower() if isinstance(v, bool) else str(v) for k, v in (d.get("game_rules") or {}).items()}
    seed = d.get("seed") if include_seed else None
    return WorldTruth(
        origin=OracleOrigin.PRACTICE_MOD,
        seed=int(seed) if seed is not None else None,
        level_name=d.get("level_name"),
        difficulty=(str(d["difficulty"]).lower() if d.get("difficulty") is not None else None),
        difficulty_locked=_opt_bool(d.get("difficulty_locked")),
        allow_commands=_opt_bool(d.get("cheats_allowed")),
        hardcore=_opt_bool(d.get("hardcore")),
        time_ticks=d.get("world_time"),
        day_time=d.get("day_time"),
        game_rules=rules,
    )


def practice_player_from_json(d: Mapping[str, Any]) -> PlayerTruth:
    inv: list[InventoryEntry] = []
    for e in d.get("inventory") or []:
        if e and e.get("item"):
            inv.append(InventoryEntry(slot=e.get("slot"), item=str(e["item"]), count=int(e.get("count", 1))))
    for slot_name, e in (d.get("armor_slots") or {}).items():
        if e and e.get("item"):
            inv.append(InventoryEntry(slot=None, item=str(e["item"]), count=int(e.get("count", 1))))
    off = d.get("offhand")
    if off and off.get("item"):
        inv.append(InventoryEntry(slot=None, item=str(off["item"]), count=int(off.get("count", 1))))
    spawn = d.get("spawn_point") or {}
    gm = str(d["gamemode"]).lower() if d.get("gamemode") else None
    return PlayerTruth(
        origin=OracleOrigin.PRACTICE_MOD,
        uuid=d.get("uuid"),
        dimension=normalize_dimension(d.get("dimension")),
        pos=_triple(d.get("pos")),
        health=d.get("health"),
        food=d.get("food"),
        game_type=gm if gm in _GAMEMODES else None,
        spawn=_triple(spawn.get("pos")) if spawn else None,
        spawn_dimension=normalize_dimension(spawn.get("dimension")) if spawn else None,
        inventory=tuple(inv),
    )


def practice_eye_target_from_json(d: Mapping[str, Any]) -> EyeTargetTruth:
    off = d.get("chunk_offset")
    return EyeTargetTruth(
        origin=OracleOrigin.PRACTICE_MOD,
        from_pos=_triple(d.get("from")),
        target=_triple(d.get("target")),
        chunk_offset=(int(off[0]), int(off[1])) if off else None,
        sinks=_opt_bool(d.get("sinks")),
        found=_opt_bool(d.get("stronghold_found")),
    )


def practice_dragon_from_json(d: Mapping[str, Any]) -> DragonTruth:
    fight = d.get("fight") or {}
    return DragonTruth(
        origin=OracleOrigin.PRACTICE_MOD,
        end_loaded=_opt_bool(d.get("end_loaded")),
        alive=_opt_bool(d.get("dragon_alive")),
        phase=d.get("phase"),
        health=d.get("health"),
        crystals_alive=d.get("crystals_alive"),
        killed=_opt_bool(fight.get("dragon_killed")),
        exit_portal=_triple(fight.get("exit_portal")),
    )


def practice_scenario_from_json(d: Mapping[str, Any]) -> ScenarioRecordTruth:
    stats = d.get("stats") or {}
    outcome = d.get("outcome")
    return ScenarioRecordTruth(
        origin=OracleOrigin.PRACTICE_MOD,
        run_id=str(d["run_id"]),
        scenario=str(d["scenario"]),
        phase=d.get("phase"),
        variant=d.get("variant"),
        kit=d.get("kit"),
        params=dict(d.get("params") or {}),
        outcome=ScenarioOutcome(outcome) if outcome else None,
        started_at=d.get("started_at"),
        start_server_tick=d.get("start_server_tick"),
        duration_ticks=d.get("duration_ticks"),
        duration_igt_ticks=d.get("duration_igt_ticks"),
        deaths=stats.get("deaths"),
        damage_taken=stats.get("damage_taken"),
        fact_ids=tuple(d.get("fact_ids") or ()),
    )


class PracticeOracleSource(BaseOracleSource, PrivilegedAdapter):
    """OracleSource over the rsg-practice mod's oracle ops (non-ruleset modes only).

    ``caller`` is the practice_client module's connected client (anything with
    ``async call(op, **args)``). Construction needs a ``MINEFLAYER_STATE_FULL`` token (the
    channel PRACTICE_MOD.md maps the mod's unfiltered state onto), so a ruleset AGENT can
    never build one. The seed is passed through only when a ``SEED`` token is also given;
    that token is verified against the installed ruleset like every other token.

    ``locate=False`` (default) answers :meth:`structures` with ``state.structures``, which
    only reports structure data the server already holds, so the list is not exhaustive
    and :meth:`structure_coverage` is unavailable. ``locate=True`` uses
    ``structures.locate`` (PROTOCOL.md: may load structure data from the generator) and is
    treated as exhaustive; the B2 field test needs this mode.
    """

    REQUIRED_CHANNELS = (Channel.MINEFLAYER_STATE_FULL,)
    origin = OracleOrigin.PRACTICE_MOD

    def __init__(self, caller: PracticeOracleCaller | None, *tokens: CapabilityToken, source_id: str = "rsg-practice", locate: bool = False) -> None:
        PrivilegedAdapter.__init__(self, *tokens)
        seed_tokens = [t for t in tokens if isinstance(t, CapabilityToken) and t.channel is Channel.SEED]
        if seed_tokens:
            verify_token(seed_tokens[0], Channel.SEED)  # a token from another ruleset raises
        self._seed_ok = bool(seed_tokens)
        self._caller = caller
        self.source_id = source_id
        self.locate = locate
        self.structures_exhaustive = locate

    def features(self) -> frozenset[OracleFeature]:
        return frozenset(
            {
                OracleFeature.WORLD,
                OracleFeature.PLAYER,
                OracleFeature.STRUCTURES,
                OracleFeature.EYE_TARGET,
                OracleFeature.DRAGON,
                OracleFeature.SCENARIO,
            }
        )

    def availability(self) -> HealthReport:
        if self._caller is None:
            return HealthReport(
                component="eval.oracle.practice_mod",
                availability=Availability.NOT_CONFIGURED,
                detail="no practice oracle client connected",
                enable_hint="build mods/rsg-practice, enable dev_mode + oracle in config/rsg-practice.json (docs/PRACTICE_MOD.md)",
            )
        return super().availability()

    async def _call(self, op: str, **args: Any) -> Any:
        if self._caller is None:
            raise NotConfigured(
                "eval.oracle.practice_mod",
                "connect the practice_client oracle client (dev_mode + oracle.enabled in config/rsg-practice.json)",
                doc="docs/PRACTICE_MOD.md",
            )
        return await self._caller.call(op, **args)

    async def world(self) -> WorldTruth:
        return practice_world_from_json(await self._call("state.world"), include_seed=self._seed_ok)

    async def player(self) -> PlayerTruth | None:
        d = await self._call("state.player", inventory=True)
        return None if d is None else practice_player_from_json(d)

    async def structures(self, query: StructureQuery) -> list[StructureTruth]:
        args: dict[str, Any] = {"kinds": list(query.kinds), "dimension": query.dimension.value}
        if query.center is not None:
            args["from"] = list(query.center)
        if query.radius_blocks is not None:
            args["radius_chunks"] = int(math.ceil(query.radius_blocks / CHUNK_BLOCKS)) + 1
        if query.max_results is not None:
            args["max"] = query.max_results
        res = await self._call("structures.locate" if self.locate else "state.structures", **args)
        raw = res.get("structures", []) if isinstance(res, Mapping) else []
        out = [s for s in (practice_structure_from_json(r) for r in raw) if s is not None]
        return filter_structures(out, query)

    async def eye_target(self, from_pos: Triple | None = None) -> EyeTargetTruth:
        args = {"from": list(from_pos)} if from_pos is not None else {}
        return practice_eye_target_from_json(await self._call("state.eye_target", **args))

    async def dragon(self) -> DragonTruth:
        return practice_dragon_from_json(await self._call("state.dragon"))

    async def scenario_record(self, run_id: str | None = None) -> ScenarioRecordTruth | None:
        d = await self._call("scenario.status")
        if d is None:
            return None
        rec = practice_scenario_from_json(d)
        if run_id is not None and rec.run_id != run_id:
            return None
        return rec
