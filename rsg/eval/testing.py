"""Test builders for the eval package (and for validation / runner tests that score runs).

Never used at run time.

    SyntheticWorld        writes a 1.16.1-shaped world folder with nbtlib: level.dat,
                          playerdata, advancements, stats, region files with structure starts
    FixtureOracleSource   an OracleSource over in-memory truth records
    FakePracticeCaller    stands in for the practice_client oracle client (``async call``)
    make_timing / make_attempt / make_manifest / RunLogBuilder
                          consistent agent-side artefacts (via the real core Event classes)
"""

import gzip
import io
import json
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import nbtlib
from nbtlib import Byte, Compound, Double, Float, Int, IntArray, List, Long, String

from rsg.core.clock import TimingSummary
from rsg.core.events import (
    ArbiterDecided,
    Death,
    EventBus,
    MemorySink,
    MilestoneReached,
    OptionSetOffered,
    PauseEnded,
    PauseStarted,
    PhaseChanged,
    RunEnded,
    RunStarted,
)
from rsg.core.records import AttemptOutcome, AttemptRecord, DeathRecord, MilestoneSplit, RunManifest
from rsg.core.ruleset import ResetRegime, Ruleset, TimingTier, default_igt_cap_minutes, retimed_igt_seconds
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension
from rsg.core.version import TICKS_PER_SECOND

from .logs import LoggedEvent
from .oracle import PRACTICE_WORLD_MARKER, REGION_DIRS, SECTOR_BYTES
from .sources import (
    AdvancementTruth,
    BaseOracleSource,
    DragonTruth,
    EyeTargetTruth,
    OracleFeature,
    OracleOrigin,
    PlayerTruth,
    ScenarioRecordTruth,
    StatsTruth,
    StructureQuery,
    StructureTruth,
    WorldTruth,
    filter_structures,
)

PLAYER_UUID = "2f1c9a4e-6b1d-4c3e-9a7b-1d2e3f4a5b6c"
SOURCE_HASH = "a" * 64
DATA_VERSION_1_16_1 = 2567


def _uuid_ints(u: str) -> list[int]:
    raw = bytes.fromhex(u.replace("-", ""))
    return [struct.unpack(">i", raw[i : i + 4])[0] for i in range(0, 16, 4)]


@dataclass
class _Structure:
    dimension: Dimension
    kind: str
    chunk: tuple[int, int]
    bounds: tuple[int, int, int, int, int, int] | None
    children: list[dict[str, Any]]
    invalid: bool = False


@dataclass
class SyntheticWorld:
    """A minimal 1.16.1 world folder, written with nbtlib. Field names follow the 1.16.1 save format."""

    root: Path
    seed: int = 1234567890123
    level_name: str = "New World"
    difficulty: int = 1
    allow_commands: bool = False
    game_type: int = 0
    hardcore: bool = False
    keep_inventory: bool = False
    time_ticks: int = 36_000
    dragon_killed: bool | None = None
    previously_killed: bool | None = None
    exit_portal: tuple[int, int, int] | None = None
    legacy_seed: bool = False
    legacy_dragon: bool = False
    player_in_level: bool = True
    player_uuid: str = PLAYER_UUID
    player_dimension: str = "minecraft:overworld"
    player_pos: tuple[float, float, float] = (0.5, 70.0, 0.5)
    player_health: float = 20.0
    seen_credits: bool = False
    inventory: list[tuple[int, str, int]] = field(default_factory=list)
    spawn: tuple[int, int, int] | None = None
    advancements: dict[str, dict[str, Any]] = field(default_factory=dict)
    stats: dict[str, dict[str, int]] = field(default_factory=dict)
    practice_marker: bool = False
    structures: list[_Structure] = field(default_factory=list)
    chunk_compression: int = 2  # 1 gzip, 2 zlib, 3 none
    version_name: str = "1.16.1"
    generate_features: bool = True
    bonus_chest: bool = False
    generator_type: str = "minecraft:noise"
    generator_settings: str = "minecraft:overworld"
    large_biomes: bool = False
    biome_source: str = "minecraft:vanilla_layered"
    generated_chunks: dict[tuple[Dimension, int, int], str] = field(default_factory=dict)
    """Saved chunks without structure starts: (dimension, cx, cz) -> ``Level.Status``."""

    # -- builders -------------------------------------------------------------------------------
    def add_structure(
        self,
        dimension: Dimension,
        kind: str,
        chunk: tuple[int, int],
        bounds: tuple[int, int, int, int, int, int] | None = None,
        *,
        template: str | None = None,
        children: list[dict[str, Any]] | None = None,
        invalid: bool = False,
    ) -> "SyntheticWorld":
        kids = list(children or [])
        if template is not None:
            kids.insert(
                0,
                {
                    "id": "minecraft:bastionremnant",
                    "BB": list(bounds) if bounds else [chunk[0] * 16, 40, chunk[1] * 16, chunk[0] * 16 + 15, 60, chunk[1] * 16 + 15],
                    "pool_element": {"element_type": "minecraft:single_pool_element", "location": template, "projection": "rigid"},
                },
            )
        self.structures.append(_Structure(dimension, kind, chunk, bounds, kids, invalid))
        return self

    def add_bastion(self, chunk: tuple[int, int], btype_prefix: str = "bridge", *, size: int = 64) -> "SyntheticWorld":
        prefix = {"bridge": "bastion/bridge/starting_pieces/entrance", "housing": "bastion/units/air_base", "stables": "bastion/hoglin_stable/air_base", "treasure": "bastion/treasure/big_air_full"}[btype_prefix]
        x0, z0 = chunk[0] * 16, chunk[1] * 16
        return self.add_structure(Dimension.NETHER, "bastion_remnant", chunk, (x0, 30, z0, x0 + size - 1, 90, z0 + size - 1), template=f"minecraft:{prefix}")

    def add_fortress(self, chunk: tuple[int, int], *, size: int = 96) -> "SyntheticWorld":
        x0, z0 = chunk[0] * 16, chunk[1] * 16
        return self.add_structure(Dimension.NETHER, "fortress", chunk, (x0, 48, z0, x0 + size - 1, 90, z0 + size - 1), children=[{"id": "minecraft:nebs", "BB": [x0, 64, z0, x0 + 18, 74, z0 + 18]}])

    def add_stronghold(self, chunk: tuple[int, int], portal_room: tuple[int, int, int, int, int, int]) -> "SyntheticWorld":
        x0, z0 = chunk[0] * 16, chunk[1] * 16
        start = [x0 + 2, 30, z0 + 2, x0 + 6, 40, z0 + 6]
        return self.add_structure(
            Dimension.OVERWORLD,
            "stronghold",
            chunk,
            None,
            children=[{"id": "minecraft:shstart", "BB": start}, {"id": "minecraft:shcc", "BB": [x0, 20, z0, x0 + 30, 40, z0 + 30]}, {"id": "minecraft:shpr", "BB": list(portal_room)}],
        )

    def generate_area(self, dimension: Dimension, center_chunk: tuple[int, int], radius_chunks: int, *, status: str = "full") -> "SyntheticWorld":
        """Save every chunk in a square of ``radius_chunks`` around ``center_chunk`` (coverage for structure truth)."""
        cx, cz = center_chunk
        for x in range(cx - radius_chunks, cx + radius_chunks + 1):
            for z in range(cz - radius_chunks, cz + radius_chunks + 1):
                self.generated_chunks[(dimension, x, z)] = status
        return self

    def set_advancement(self, adv_id: str, *, done: bool = True, criteria: Mapping[str, str] | None = None) -> "SyntheticWorld":
        self.advancements[adv_id] = {"criteria": dict(criteria or {"done": "2026-10-04 12:00:00 +0000"}), "done": done}
        return self

    def set_stat(self, category: str, key: str, value: int) -> "SyntheticWorld":
        self.stats.setdefault(category, {})[key] = value
        return self

    # -- writing -------------------------------------------------------------------------------------
    def _player_nbt(self) -> Compound:
        inv = List[Compound]([Compound({"Slot": Byte(s), "id": String(i), "Count": Byte(c)}) for s, i, c in self.inventory])
        p = Compound(
            {
                "UUID": IntArray(_uuid_ints(self.player_uuid)),
                "Dimension": String(self.player_dimension),
                "Pos": List[Double]([Double(v) for v in self.player_pos]),
                "Health": Float(self.player_health),
                "foodLevel": Int(20),
                "playerGameType": Int(self.game_type),
                "seenCredits": Byte(1 if self.seen_credits else 0),
                "Inventory": inv,
            }
        )
        if self.spawn is not None:
            p["SpawnX"], p["SpawnY"], p["SpawnZ"] = Int(self.spawn[0]), Int(self.spawn[1]), Int(self.spawn[2])
            p["SpawnDimension"] = String("minecraft:overworld")
        return p

    def _level_nbt(self) -> nbtlib.File:
        data = Compound(
            {
                "LevelName": String(self.level_name),
                "DataVersion": Int(DATA_VERSION_1_16_1),
                "Version": Compound({"Name": String(self.version_name), "Id": Int(DATA_VERSION_1_16_1), "Snapshot": Byte(0)}),
                "Difficulty": Byte(self.difficulty),
                "DifficultyLocked": Byte(0),
                "allowCommands": Byte(1 if self.allow_commands else 0),
                "GameType": Int(self.game_type),
                "hardcore": Byte(1 if self.hardcore else 0),
                "Time": Long(self.time_ticks),
                "DayTime": Long(self.time_ticks),
                "GameRules": Compound({"keepInventory": String("true" if self.keep_inventory else "false"), "doDaylightCycle": String("true")}),
            }
        )
        if self.legacy_seed:
            data["RandomSeed"] = Long(self.seed)
        else:
            biome_source = Compound({"type": String(self.biome_source), "seed": Long(self.seed), "large_biomes": Byte(1 if self.large_biomes else 0), "legacy_biome_init_layer": Byte(0)})
            generator = Compound({"type": String(self.generator_type), "seed": Long(self.seed), "biome_source": biome_source})
            if self.generator_type == "minecraft:noise":
                generator["settings"] = String(self.generator_settings)
            dims = Compound(
                {
                    "minecraft:overworld": Compound({"type": String("minecraft:overworld"), "generator": generator}),
                    "minecraft:the_nether": Compound({"type": String("minecraft:the_nether"), "generator": Compound({"type": String("minecraft:noise"), "settings": String("minecraft:nether"), "seed": Long(self.seed)})}),
                    "minecraft:the_end": Compound({"type": String("minecraft:the_end"), "generator": Compound({"type": String("minecraft:noise"), "settings": String("minecraft:end"), "seed": Long(self.seed)})}),
                }
            )
            data["WorldGenSettings"] = Compound(
                {"seed": Long(self.seed), "generate_features": Byte(1 if self.generate_features else 0), "bonus_chest": Byte(1 if self.bonus_chest else 0), "dimensions": dims}
            )
        if self.dragon_killed is not None:
            fight = Compound({"DragonKilled": Byte(1 if self.dragon_killed else 0), "PreviouslyKilled": Byte(1 if self.previously_killed else 0), "NeedsStateScanning": Byte(0)})
            if self.exit_portal is not None:
                fight["ExitPortalLocation"] = Compound({"X": Int(self.exit_portal[0]), "Y": Int(self.exit_portal[1]), "Z": Int(self.exit_portal[2])})
            if self.legacy_dragon:
                data["DimensionData"] = Compound({"1": Compound({"DragonFight": fight})})
            else:
                data["DragonFight"] = fight
        if self.player_in_level:
            data["Player"] = self._player_nbt()
        return nbtlib.File({"Data": data}, gzipped=True)

    def _chunk_bytes(self, structs: list[_Structure], cx: int, cz: int, status: str = "full") -> bytes:
        starts = Compound()
        for s in structs:
            if s.invalid:
                starts[s.kind] = Compound({"id": String("INVALID")})
                continue
            entry = Compound({"id": String(s.kind), "ChunkX": Int(s.chunk[0]), "ChunkZ": Int(s.chunk[1]), "references": Int(0)})
            if s.bounds is not None:
                entry["BB"] = IntArray(list(s.bounds))
            entry["Children"] = List[Compound]([_to_nbt(c) for c in s.children])
            starts[s.kind] = entry
        starts.setdefault("village", Compound({"id": String("INVALID")}))
        root = nbtlib.File(
            {
                "DataVersion": Int(DATA_VERSION_1_16_1),
                "Level": Compound(
                    {"xPos": Int(cx), "zPos": Int(cz), "Status": String(status), "Structures": Compound({"Starts": starts, "References": Compound()})}
                ),
            }
        )
        buf = io.BytesIO()
        root.write(buf)
        raw = buf.getvalue()
        if self.chunk_compression == 2:
            return zlib.compress(raw)
        if self.chunk_compression == 1:
            return gzip.compress(raw)
        return raw

    def _write_regions(self) -> None:
        by_region: dict[tuple[Dimension, int, int], dict[tuple[int, int], list[_Structure]]] = {}
        for s in self.structures:
            cx, cz = s.chunk
            by_region.setdefault((s.dimension, cx >> 5, cz >> 5), {}).setdefault((cx, cz), []).append(s)
        for (dim, cx, cz) in self.generated_chunks:
            by_region.setdefault((dim, cx >> 5, cz >> 5), {}).setdefault((cx, cz), [])
        for (dim, rx, rz), chunks in by_region.items():
            header = bytearray(2 * SECTOR_BYTES)
            body = bytearray()
            sector = 2
            for (cx, cz), structs in sorted(chunks.items()):
                status = "full" if structs else self.generated_chunks.get((dim, cx, cz), "full")
                payload = self._chunk_bytes(structs, cx, cz, status)
                blob = (len(payload) + 1).to_bytes(4, "big") + bytes([self.chunk_compression]) + payload
                n_sectors = (len(blob) + SECTOR_BYTES - 1) // SECTOR_BYTES
                blob += b"\0" * (n_sectors * SECTOR_BYTES - len(blob))
                idx = (cx & 31) + (cz & 31) * 32
                header[idx * 4 : idx * 4 + 3] = sector.to_bytes(3, "big")
                header[idx * 4 + 3] = n_sectors
                header[SECTOR_BYTES + idx * 4 : SECTOR_BYTES + idx * 4 + 4] = (1_790_000_000).to_bytes(4, "big")
                body += blob
                sector += n_sectors
            rdir = self.root / REGION_DIRS[dim]
            rdir.mkdir(parents=True, exist_ok=True)
            (rdir / f"r.{rx}.{rz}.mca").write_bytes(bytes(header) + bytes(body))

    def write(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        self._level_nbt().save(self.root / "level.dat")
        if not self.player_in_level:
            (self.root / "playerdata").mkdir(exist_ok=True)
            nbtlib.File(self._player_nbt(), gzipped=True).save(self.root / "playerdata" / f"{self.player_uuid}.dat")
        (self.root / "advancements").mkdir(exist_ok=True)
        (self.root / "advancements" / f"{self.player_uuid}.json").write_text(json.dumps({**self.advancements, "DataVersion": DATA_VERSION_1_16_1}), encoding="utf-8")
        (self.root / "stats").mkdir(exist_ok=True)
        (self.root / "stats" / f"{self.player_uuid}.json").write_text(json.dumps({"stats": self.stats, "DataVersion": DATA_VERSION_1_16_1}), encoding="utf-8")
        if self.practice_marker:
            (self.root / PRACTICE_WORLD_MARKER).parent.mkdir(parents=True, exist_ok=True)
            (self.root / PRACTICE_WORLD_MARKER).write_text(json.dumps({"schema": "rsg-practice/world-marker@1"}), encoding="utf-8")
        self._write_regions()
        return self.root

    def completed_run(self, *, deaths: int = 0, play_ticks: int | None = None, created: str = "2026-10-04 12:05:00 +0000") -> "SyntheticWorld":
        """Mark the world as a finished run: dragon killed, credits seen, the usual advancements and stats."""
        self.dragon_killed = True
        self.previously_killed = True
        self.exit_portal = (0, 64, 0)
        self.seen_credits = True
        for adv in (
            "minecraft:story/enter_the_nether",
            "minecraft:nether/obtain_blaze_rod",
            "minecraft:story/follow_ender_eye",
            "minecraft:story/enter_the_end",
            "minecraft:end/kill_dragon",
        ):
            self.set_advancement(adv, criteria={"c": created})
        self.set_stat("minecraft:custom", "minecraft:deaths", deaths)
        self.set_stat("minecraft:custom", "minecraft:leave_game", 0)
        if play_ticks is not None:
            self.set_stat("minecraft:custom", "minecraft:play_one_minute", play_ticks)
        return self


def _to_nbt(v: Any) -> Any:
    if isinstance(v, Mapping):
        return Compound({str(k): _to_nbt(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        if all(isinstance(x, int) and not isinstance(x, bool) for x in v) and v:
            return IntArray(list(v))
        items = [_to_nbt(x) for x in v]
        return List[type(items[0])](items) if items else List[Compound]([])
    if isinstance(v, bool):
        return Byte(1 if v else 0)
    if isinstance(v, int):
        return Int(v)
    if isinstance(v, float):
        return Double(v)
    return String(str(v))


# --- fixtures ----------------------------------------------------------------------------------------


class FixtureOracleSource(BaseOracleSource):
    """In-memory OracleSource; features are exactly the truths given (structures are exhaustive by construction)."""

    structures_exhaustive = True

    def __init__(
        self,
        *,
        world: WorldTruth | None = None,
        player: PlayerTruth | None = None,
        advancements: Mapping[str, AdvancementTruth] | None = None,
        stats: StatsTruth | None = None,
        structures: Iterable[StructureTruth] | None = None,
        eye_target: EyeTargetTruth | None = None,
        dragon: DragonTruth | None = None,
        scenarios: Iterable[ScenarioRecordTruth] | None = None,
        source_id: str = "fixture",
    ) -> None:
        self.origin = OracleOrigin.FIXTURE
        self.source_id = source_id
        self._world, self._player, self._stats, self._eye, self._dragon = world, player, stats, eye_target, dragon
        self._adv = dict(advancements) if advancements is not None else None
        self._structs = list(structures) if structures is not None else None
        self._scen = list(scenarios) if scenarios is not None else None

    def features(self) -> frozenset[OracleFeature]:
        have = {
            OracleFeature.WORLD: self._world,
            OracleFeature.PLAYER: self._player,
            OracleFeature.ADVANCEMENTS: self._adv,
            OracleFeature.STATS: self._stats,
            OracleFeature.STRUCTURES: self._structs,
            OracleFeature.EYE_TARGET: self._eye,
            OracleFeature.DRAGON: self._dragon,
            OracleFeature.SCENARIO: self._scen,
        }
        return frozenset(k for k, v in have.items() if v is not None)

    async def world(self) -> WorldTruth:
        if self._world is None:
            raise self._unavailable(OracleFeature.WORLD)
        return self._world

    async def player(self) -> PlayerTruth | None:
        if OracleFeature.PLAYER not in self.features():
            raise self._unavailable(OracleFeature.PLAYER)
        return self._player

    async def advancements(self) -> dict[str, AdvancementTruth]:
        if self._adv is None:
            raise self._unavailable(OracleFeature.ADVANCEMENTS)
        return dict(self._adv)

    async def stats(self) -> StatsTruth:
        if self._stats is None:
            raise self._unavailable(OracleFeature.STATS)
        return self._stats

    async def structures(self, query: StructureQuery) -> list[StructureTruth]:
        if self._structs is None:
            raise self._unavailable(OracleFeature.STRUCTURES)
        return filter_structures(self._structs, query)

    async def eye_target(self, from_pos: tuple[float, float, float] | None = None) -> EyeTargetTruth:
        if self._eye is None:
            raise self._unavailable(OracleFeature.EYE_TARGET)
        return self._eye

    async def dragon(self) -> DragonTruth:
        if self._dragon is None:
            raise self._unavailable(OracleFeature.DRAGON)
        return self._dragon

    async def scenario_record(self, run_id: str | None = None) -> ScenarioRecordTruth | None:
        if self._scen is None:
            raise self._unavailable(OracleFeature.SCENARIO)
        for r in reversed(self._scen):
            if run_id is None or r.run_id == run_id:
                return r
        return None


class FakePracticeCaller:
    """Answers practice-oracle ops from a table (value or ``fn(**args)``); records every call."""

    def __init__(self, responses: Mapping[str, Any]) -> None:
        self.responses = dict(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, op: str, **args: Any) -> Any:
        self.calls.append((op, args))
        if op not in self.responses:
            raise RuntimeError(f"{op}: not_implemented")
        r = self.responses[op]
        return r(**args) if callable(r) else r


# --- agent-side artefacts -------------------------------------------------------------------------------


def make_timing(
    igt_s: float,
    *,
    tier: TimingTier = TimingTier.PAUSE,
    rta_s: float | None = None,
    pauses: int = 0,
    paused_s: float = 0.0,
    igt_source: str = "agent_estimate",
    cap_minutes: float | None = None,
) -> TimingSummary:
    cap = cap_minutes if cap_minutes is not None else default_igt_cap_minutes(tier)
    applies, retimed = retimed_igt_seconds(igt_s, paused_s)
    return TimingSummary(
        igt_seconds=igt_s,
        igt_source=igt_source,
        rta_seconds=rta_s if rta_s is not None else igt_s + paused_s,
        pause_count=pauses,
        paused_seconds=paused_s,
        paused_by_reason={"strategist": paused_s} if paused_s else {},
        retime_applies=applies,
        retimed_igt_seconds=retimed,
        igt_cap_minutes=cap,
        over_cap=igt_s > cap * 60.0,
    )


DEFAULT_PATH: tuple[tuple[str, str], ...] = (
    ("overworld_kit", "ow.kit_complete"),
    ("portal", "portal.entered_nether"),
    ("nether_search", "nether.bastion_bearing"),
    ("pearls", "pearls.pearls_12"),
    ("fortress", "fortress.rods_7"),
    ("exit_locate", "exit.estimate"),
    ("stronghold", "stronghold.entered"),
    ("end_arrival", "end.arrived"),
    ("dragon", "dragon.killed"),
)


def make_attempt(
    run_id: str,
    *,
    index: int | None = 0,
    campaign_id: str | None = "c1",
    outcome: AttemptOutcome = AttemptOutcome.COMPLETED,
    igt_s: float = 3600.0,
    tier: TimingTier = TimingTier.PAUSE,
    regime: ResetRegime = ResetRegime.NO_RESET,
    seed: str | None = None,
    verified: bool | None = True,
    deaths: Sequence[DeathRecord] = (),
    phases_reached: int | None = None,
    source_hash: str = SOURCE_HASH,
    option_set_log: str | None = "options.jsonl",
    resets: int = 0,
    wall_clock_total_s: float | None = None,
    pauses: int = 0,
    paused_s: float = 0.0,
) -> AttemptRecord:
    """An attempt whose splits walk the default phase path evenly (all phases when completed)."""
    n = len(DEFAULT_PATH) if phases_reached is None else phases_reached
    if outcome is AttemptOutcome.COMPLETED:
        n = len(DEFAULT_PATH)
    path = DEFAULT_PATH[:n]
    step = igt_s / max(1, len(DEFAULT_PATH))
    splits = tuple(MilestoneSplit(milestone_id=m, phase=p, igt_seconds=step * (i + 1)) for i, (p, m) in enumerate(path))
    if outcome is AttemptOutcome.COMPLETED:
        splits = splits + (MilestoneSplit(milestone_id="dragon.exit_portal_entered", phase="dragon", igt_seconds=igt_s),)
    if outcome is AttemptOutcome.NOT_CONFIGURED:
        splits = ()
    terminal = path[-1][0] if path and outcome is not AttemptOutcome.NOT_CONFIGURED else None
    return AttemptRecord(
        run_id=run_id,
        campaign_id=campaign_id,
        attempt_index=index,
        regime=regime.value,
        timing_tier=tier.value,
        seed=seed,
        outcome=outcome,
        terminal_phase=terminal,
        timing=make_timing(igt_s, tier=tier, pauses=pauses, paused_s=paused_s),
        deaths=tuple(deaths),
        splits=splits,
        option_set_log=option_set_log,
        event_log="events.jsonl",
        verified=verified,
        source_hash=source_hash,
        resets=resets,
        wall_clock_total_s=wall_clock_total_s,
    )


def death(phase: str, cause: str = "lava", *, dimension: str = "minecraft:the_nether", recoverable: bool = True) -> DeathRecord:
    return DeathRecord(phase=phase, cause=cause, dimension=dimension, position=None, igt_seconds=None, recoverable=recoverable)


def make_manifest(run_id: str, ruleset: Ruleset, *, source_hash: str = SOURCE_HASH, config_hash: str = "c" * 64, created_utc: str = "2026-10-04T12:00:00Z") -> RunManifest:
    return RunManifest(
        run_id=run_id,
        created_utc=created_utc,
        ruleset=ruleset.model_dump(mode="json"),
        ruleset_hash=ruleset.ruleset_hash(),
        config_hash=config_hash,
        source_hash=source_hash,
        model_ids={"strategist": "test-model"},
        body_kind="pixel",
    )


class RunLogBuilder:
    """Builds an agent event log with the real core Event classes and EventBus sequencing."""

    def __init__(self, run_id: str, wall0: float = 1000.0) -> None:
        self.bus = EventBus(run_id=run_id)
        self.sink = MemorySink()
        self.bus.add_sink(self.sink)
        self.wall0 = wall0

    def _stamp(self, igt_s: float) -> Stamp:
        return Stamp(tick=int(round(igt_s * TICKS_PER_SECOND)), wall=self.wall0 + igt_s)

    def start(self, ruleset_hash: str, igt_s: float = 0.0) -> "RunLogBuilder":
        self.bus.publish(RunStarted(ruleset_hash=ruleset_hash, mode="ruleset_pause", body_kind="pixel", stamp=self._stamp(igt_s)))
        return self

    def phase(self, new: str, igt_s: float, old: str | None = None, epoch: int = 0) -> "RunLogBuilder":
        self.bus.publish(PhaseChanged(old=old, new=new, stage_epoch=epoch, stamp=self._stamp(igt_s)))
        return self

    def milestone(self, milestone_id: str, phase: str, igt_s: float) -> "RunLogBuilder":
        self.bus.publish(MilestoneReached(milestone_id=milestone_id, phase=phase, evidence_count=1, stamp=self._stamp(igt_s)))
        return self

    def decision(self, offered: Sequence[str], chosen: str | None, igt_s: float) -> "RunLogBuilder":
        self.bus.publish(OptionSetOffered(view_seq=1, stage_epoch=0, offered=list(offered), removed=[], stamp=self._stamp(igt_s)))
        self.bus.publish(ArbiterDecided(arbiter="coded", chosen=chosen, call_id="c", latency_ms=1.0, status="ok", stamp=self._stamp(igt_s)))
        return self

    def died(self, phase: str, igt_s: float, cause: str = "lava") -> "RunLogBuilder":
        self.bus.publish(Death(cause=cause, dimension="minecraft:the_nether", position=None, phase=phase, recoverable=True, stamp=self._stamp(igt_s)))
        return self

    def paused(self, igt_s: float, duration_s: float, reason: str = "strategist") -> "RunLogBuilder":
        self.bus.publish(PauseStarted(reason=reason, variant="esc_menu", stamp=self._stamp(igt_s)))
        self.bus.publish(PauseEnded(reason=reason, duration_s=duration_s, stamp=self._stamp(igt_s)))
        return self

    def end(self, outcome: AttemptOutcome, igt_s: float, terminal_phase: str | None = None) -> "RunLogBuilder":
        self.bus.publish(RunEnded(outcome=outcome.value, terminal_phase=terminal_phase, stamp=self._stamp(igt_s)))
        return self

    def full_run(self, ruleset_hash: str, igt_s: float, *, outcome: AttemptOutcome = AttemptOutcome.COMPLETED, deaths: Sequence[str] = ()) -> "RunLogBuilder":
        """A plausible run walking the default phase path, with option sets and decisions."""
        self.start(ruleset_hash)
        step = igt_s / len(DEFAULT_PATH)
        prev = None
        n = len(DEFAULT_PATH) if outcome is AttemptOutcome.COMPLETED else max(1, len(DEFAULT_PATH) // 2)
        for i, (phase, ms) in enumerate(DEFAULT_PATH[:n]):
            t = step * i
            self.phase(phase, t, old=prev)
            self.decision([f"{phase}.a", f"{phase}.b"], f"{phase}.a", t + 1)
            if phase in deaths:
                self.died(phase, t + 2)
            self.milestone(ms, phase, step * (i + 1))
            prev = phase
        if outcome is AttemptOutcome.COMPLETED:
            self.milestone("dragon.exit_portal_entered", "dragon", igt_s)
        self.end(outcome, igt_s, terminal_phase=prev)
        return self

    def records(self) -> list[dict[str, Any]]:
        return [e.to_record() for e in self.sink.events]

    def events(self) -> list[LoggedEvent]:
        return [LoggedEvent.from_event(e) for e in self.sink.events]

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in self.records()), encoding="utf-8")
        return path

