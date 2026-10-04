"""Post-run world-file oracle (EVAL_POSTRUN, nbtlib).

Reads the saved 1.16.1 world after the run has terminated and turns it into truth
records (:mod:`rsg.eval.sources`):

* ``level.dat``: seed (``WorldGenSettings.seed``, legacy ``RandomSeed``), version,
  difficulty, ``allowCommands``, game type, hardcore, time, game rules, the dragon fight
  (``DragonFight`` or legacy ``DimensionData.1.DragonFight``) and the single-player
  ``Player`` compound;
* ``playerdata/<uuid>.dat``: used when level.dat has no ``Player``;
* ``advancements/<uuid>.json`` and ``stats/<uuid>.json``;
* region files (``region/``, ``DIM-1/region/``, ``DIM1/region/``): structure starts for
  ground truth (bastions with their type, fortresses, strongholds with the portal room);
* the rsg-practice world marker ``data/rsg_practice.json`` (a world opened with the
  practice mod can never be certified).

Construction needs ``WORLD_FILES`` and ``SEED`` capability tokens, which only the
EVAL_POSTRUN evaluator and the VALIDATION validator hold. The AGENT can never import this
module in a ruleset run (``rsg.eval`` and ``nbtlib`` are on the agent's import denylist).

Field names follow the 1.16.1 save format; they are exercised here against synthetic
worlds written with nbtlib (rsg.eval.testing) and are untested against a real save until
a 1.16.1 client is available (see docs/modules/eval.md).
"""

import gzip
import io
import json
import uuid as uuid_mod
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

import nbtlib
import numpy as np

from rsg.core.availability import Availability, HealthReport
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter
from rsg.core.units import Dimension, chunk_coord

from .errors import WorldFileError
from .sources import (
    AdvancementTruth,
    BaseOracleSource,
    BastionType,
    BoundingBox,
    InventoryEntry,
    OracleFeature,
    OracleOrigin,
    PlayerTruth,
    StatsTruth,
    StructureCoverage,
    StructureKind,
    StructureQuery,
    StructureTruth,
    WorldTruth,
    bastion_type_from_template,
    chunks_in_disc,
    filter_structures,
    normalize_dimension,
    normalize_structure_kind,
)

REGION_DIRS: dict[Dimension, str] = {
    Dimension.OVERWORLD: "region",
    Dimension.NETHER: "DIM-1/region",
    Dimension.END: "DIM1/region",
}
"""Region directories of a 1.16.1 single-player world, relative to the world folder."""

DIFFICULTY_NAMES = {0: "peaceful", 1: "easy", 2: "normal", 3: "hard"}
GAME_TYPE_NAMES = {0: "survival", 1: "creative", 2: "adventure", 3: "spectator"}
PRACTICE_WORLD_MARKER = Path("data") / "rsg_practice.json"
"""Written by the rsg-practice mod into every world it opens (docs/PRACTICE_MOD.md)."""

CHUNK_STATUS_ORDER: tuple[str, ...] = (
    "empty",
    "structure_starts",
    "structure_references",
    "biomes",
    "noise",
    "surface",
    "carvers",
    "liquid_carvers",
    "features",
    "light",
    "spawn",
    "heightmaps",
    "full",
)
"""1.16.1 ``ChunkStatus`` order (``Level.Status``). A chunk at ``structure_starts`` or
later has had its structure starts decided, so the absence of a start there is truth."""

STRUCTURE_STARTS_STATUS = "structure_starts"


def status_has_structure_starts(status: str | None) -> bool:
    """Whether a saved chunk's status is at or past ``structure_starts``."""
    if not status:
        return False
    s = status.split(":", 1)[-1].strip().lower()
    if s not in CHUNK_STATUS_ORDER:
        return False
    return CHUNK_STATUS_ORDER.index(s) >= CHUNK_STATUS_ORDER.index(STRUCTURE_STARTS_STATUS)


SECTOR_BYTES = 4096
REGION_CHUNKS = 32
"""Anvil file format: a region file holds 32 x 32 chunks (file-format constant, not a game rule)."""
_COMPRESSION_GZIP, _COMPRESSION_ZLIB, _COMPRESSION_NONE = 1, 2, 3
_EXTERNAL_FLAG = 0x80


def plain(tag: Any) -> Any:
    """nbtlib tag tree to plain Python (dicts, lists, ints, floats, strings)."""
    if isinstance(tag, Mapping):
        return {str(k): plain(v) for k, v in tag.items()}
    if isinstance(tag, np.ndarray):
        return [int(x) for x in tag.tolist()]
    if isinstance(tag, (list, tuple)):
        return [plain(v) for v in tag]
    if isinstance(tag, str):
        return str(tag)
    if isinstance(tag, bool):
        return tag
    if isinstance(tag, int):
        return int(tag)
    if isinstance(tag, float):
        return float(tag)
    if hasattr(tag, "unpack"):
        return plain(tag.unpack())
    return tag


def load_nbt_file(path: Path) -> dict[str, Any]:
    """Load a (gzipped or plain) NBT file as plain Python."""
    if not path.is_file():
        raise WorldFileError(f"missing NBT file: {path}")
    try:
        return plain(nbtlib.load(path))
    except Exception as exc:  # nbtlib raises several types on malformed data
        raise WorldFileError(f"cannot parse NBT file {path}: {exc}") from exc


def parse_nbt_bytes(data: bytes) -> dict[str, Any]:
    return plain(nbtlib.File.parse(io.BytesIO(data)))


def uuid_from_int_array(values: Any) -> str | None:
    """1.16 stores UUIDs as four signed big-endian ints."""
    try:
        ints = [int(v) for v in values]
    except TypeError:
        return None
    if len(ints) != 4:
        return None
    raw = b"".join((i & 0xFFFFFFFF).to_bytes(4, "big") for i in ints)
    return str(uuid_mod.UUID(bytes=raw))


def _triple(v: Any) -> tuple[float, float, float] | None:
    if isinstance(v, Mapping):
        try:
            return (float(v["X"]), float(v["Y"]), float(v["Z"]))
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(v, (list, tuple)) and len(v) == 3:
        return (float(v[0]), float(v[1]), float(v[2]))
    return None


def _bool(v: Any) -> bool | None:
    return None if v is None else bool(v)


# --- region files ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RegionChunk:
    local_x: int
    local_z: int
    timestamp: int
    nbt: dict[str, Any]


class RegionFile:
    """Minimal Anvil (``.mca``) reader: 4 KiB location table, 4 KiB timestamps, sectors."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.region_x, self.region_z = self._coords_from_name(self.path.name)

    @staticmethod
    def _coords_from_name(name: str) -> tuple[int | None, int | None]:
        parts = name.split(".")
        if len(parts) == 4 and parts[0] == "r" and parts[3] == "mca":
            try:
                return int(parts[1]), int(parts[2])
            except ValueError:
                pass
        return None, None

    def chunks(self) -> Iterator[RegionChunk]:
        data = self.path.read_bytes()
        if len(data) < 2 * SECTOR_BYTES:
            return
        for idx in range(REGION_CHUNKS * REGION_CHUNKS):
            entry = data[idx * 4 : idx * 4 + 4]
            offset = int.from_bytes(entry[:3], "big")
            sectors = entry[3]
            if offset == 0 or sectors == 0:
                continue
            ts = int.from_bytes(data[SECTOR_BYTES + idx * 4 : SECTOR_BYTES + idx * 4 + 4], "big")
            start = offset * SECTOR_BYTES
            if start + 5 > len(data):
                raise WorldFileError(f"{self.path}: chunk {idx} points past the end of the file")
            length = int.from_bytes(data[start : start + 4], "big")
            ctype = data[start + 4]
            payload = data[start + 5 : start + 4 + length]
            if ctype & _EXTERNAL_FLAG:
                # Oversized chunks live in c.X.Z.mcc next to the region file (rare; not in 1.16.1
                # vanilla, which caps chunk size). Skipped explicitly rather than misread.
                continue
            try:
                if ctype == _COMPRESSION_ZLIB:
                    raw = zlib.decompress(payload)
                elif ctype == _COMPRESSION_GZIP:
                    raw = gzip.decompress(payload)
                elif ctype == _COMPRESSION_NONE:
                    raw = payload
                else:
                    raise WorldFileError(f"{self.path}: chunk {idx} has unknown compression {ctype}")
                nbt = parse_nbt_bytes(raw)
            except WorldFileError:
                raise
            except Exception as exc:
                raise WorldFileError(f"{self.path}: chunk {idx} is malformed: {exc}") from exc
            yield RegionChunk(local_x=idx % REGION_CHUNKS, local_z=idx // REGION_CHUNKS, timestamp=ts, nbt=nbt)


def _find_template(node: Any) -> str | None:
    """First jigsaw template location in a structure piece tree (``pool_element.location``)."""
    if isinstance(node, Mapping):
        for key in ("location", "Location", "Template", "template"):
            v = node.get(key)
            if isinstance(v, str) and "/" in v:
                return v
        for v in node.values():
            hit = _find_template(v)
            if hit:
                return hit
    elif isinstance(node, list):
        for v in node:
            hit = _find_template(v)
            if hit:
                return hit
    return None


def _piece_id(piece: Mapping[str, Any]) -> str:
    return normalize_structure_kind(str(piece.get("id", "")))


def structures_from_chunk(chunk_nbt: Mapping[str, Any], dimension: Dimension) -> list[StructureTruth]:
    """Structure starts stored in one chunk (1.16.1: ``Level.Structures.Starts``)."""
    level = chunk_nbt.get("Level", chunk_nbt)
    structures = level.get("Structures") or level.get("structures") or {}
    starts = structures.get("Starts") or structures.get("starts") or {}
    out: list[StructureTruth] = []
    for name, start in starts.items():
        if not isinstance(start, Mapping):
            continue
        sid = str(start.get("id", name))
        if sid.upper() == "INVALID":
            continue
        kind = normalize_structure_kind(str(name) or sid)
        cx = start.get("ChunkX", level.get("xPos"))
        cz = start.get("ChunkZ", level.get("zPos"))
        if cx is None or cz is None:
            continue
        children = [c for c in (start.get("Children") or []) if isinstance(c, Mapping)]
        bounds = None
        if start.get("BB") is not None:
            try:
                bounds = BoundingBox.from_seq(start["BB"])
            except ValueError:
                bounds = None
        if bounds is None:
            for c in children:
                if c.get("BB") is not None:
                    try:
                        bb = BoundingBox.from_seq(c["BB"])
                    except ValueError:
                        continue
                    bounds = bb if bounds is None else bounds.union(bb)
        template = None
        btype: BastionType | None = None
        if kind == StructureKind.BASTION.value:
            template = _find_template(children[0]) if children else None
            btype = bastion_type_from_template(template)
        portal_room = None
        stair_chunk = None
        if kind == StructureKind.STRONGHOLD.value:
            for c in children:
                pid = _piece_id(c)
                if pid.endswith("shpr") and c.get("BB") is not None:
                    portal_room = BoundingBox.from_seq(c["BB"])
                if pid.endswith("shstart") and c.get("BB") is not None:
                    bb = BoundingBox.from_seq(c["BB"])
                    stair_chunk = (chunk_coord(bb.min_x), chunk_coord(bb.min_z))
        out.append(
            StructureTruth(
                kind=kind,
                dimension=dimension,
                chunk=(int(cx), int(cz)),
                bounds=bounds,
                bastion_type=btype,
                start_template=template,
                portal_room=portal_room,
                starter_staircase_chunk=stair_chunk,
                origin=OracleOrigin.WORLD_FILES,
            )
        )
    return out


# --- level.dat / player / advancements / stats --------------------------------------------------------------


def _dragon_fight(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    fight = data.get("DragonFight")
    if isinstance(fight, Mapping):
        return fight
    dim_data = data.get("DimensionData") or {}
    legacy = dim_data.get("1") if isinstance(dim_data, Mapping) else None
    if isinstance(legacy, Mapping) and isinstance(legacy.get("DragonFight"), Mapping):
        return legacy["DragonFight"]
    return None


LEGACY_GENERATOR_NAMES: dict[str, tuple[str, str | None, bool, str | None]] = {
    "default": ("minecraft:noise", "minecraft:overworld", False, "minecraft:vanilla_layered"),
    "flat": ("minecraft:flat", None, False, None),
    "amplified": ("minecraft:noise", "minecraft:amplified", False, "minecraft:vanilla_layered"),
    "largebiomes": ("minecraft:noise", "minecraft:overworld", True, "minecraft:vanilla_layered"),
    "debug_all_block_states": ("minecraft:debug", None, False, None),
}
"""Pre-1.16 ``generatorName`` values mapped onto the 1.16 generator description."""


def _overworld_generator(data: Mapping[str, Any], wgs: Mapping[str, Any] | None) -> tuple[str | None, str | None, bool | None, str | None]:
    """(generator type, noise settings, large biomes, biome source type) of the overworld, ``None`` where unknown.

    1.16.1: ``WorldGenSettings.dimensions."minecraft:overworld".generator`` with ``type``
    (``minecraft:noise`` / ``minecraft:flat`` / ``minecraft:debug``), ``settings``
    (``minecraft:overworld``, ``minecraft:amplified`` ...) and
    ``biome_source.large_biomes``. Older saves carry ``generatorName`` instead.
    """
    if wgs is not None:
        dims = wgs.get("dimensions")
        ow = dims.get("minecraft:overworld") if isinstance(dims, Mapping) else None
        gen = ow.get("generator") if isinstance(ow, Mapping) else None
        if isinstance(gen, Mapping):
            gtype = gen.get("type")
            settings = gen.get("settings")
            bsrc = gen.get("biome_source")
            large = _bool(bsrc.get("large_biomes")) if isinstance(bsrc, Mapping) else None
            btype = bsrc.get("type") if isinstance(bsrc, Mapping) else None
            return (str(gtype) if gtype is not None else None, settings if isinstance(settings, str) else None, large, str(btype) if btype is not None else None)
    name = data.get("generatorName")
    if isinstance(name, str) and name.lower() in LEGACY_GENERATOR_NAMES:
        return LEGACY_GENERATOR_NAMES[name.lower()]
    return (None, None, None, None)


def world_truth_from_level(level: Mapping[str, Any], *, include_seed: bool, practice_marker: bool | None) -> WorldTruth:
    data = level.get("Data", level)
    if not isinstance(data, Mapping):
        raise WorldFileError("level.dat has no Data compound")
    seed = None
    wgs = data.get("WorldGenSettings")
    wgs = wgs if isinstance(wgs, Mapping) else None
    if include_seed:
        if wgs is not None and wgs.get("seed") is not None:
            seed = int(wgs["seed"])
        elif data.get("RandomSeed") is not None:
            seed = int(data["RandomSeed"])
    gen = _overworld_generator(data, wgs)
    version = data.get("Version") if isinstance(data.get("Version"), Mapping) else {}
    fight = _dragon_fight(data)
    exit_portal = _triple(fight.get("ExitPortalLocation")) if fight else None
    diff = data.get("Difficulty")
    gtype = data.get("GameType")
    return WorldTruth(
        origin=OracleOrigin.WORLD_FILES,
        seed=seed,
        level_name=data.get("LevelName"),
        version_name=version.get("Name"),
        data_version=data.get("DataVersion"),
        generate_features=_bool(wgs.get("generate_features")) if wgs is not None else _bool(data.get("MapFeatures")),
        bonus_chest=_bool(wgs.get("bonus_chest")) if wgs is not None else None,
        overworld_generator_type=gen[0],
        overworld_generator_settings=gen[1],
        large_biomes=gen[2],
        overworld_biome_source=gen[3],
        difficulty=DIFFICULTY_NAMES.get(int(diff)) if diff is not None else None,
        difficulty_locked=_bool(data.get("DifficultyLocked")),
        allow_commands=_bool(data.get("allowCommands")),
        hardcore=_bool(data.get("hardcore")),
        game_type=GAME_TYPE_NAMES.get(int(gtype)) if gtype is not None else None,
        time_ticks=data.get("Time"),
        day_time=data.get("DayTime"),
        game_rules={str(k): str(v) for k, v in (data.get("GameRules") or {}).items()},
        dragon_killed=_bool(fight.get("DragonKilled")) if fight else None,
        dragon_previously_killed=_bool(fight.get("PreviouslyKilled")) if fight else None,
        exit_portal=exit_portal,
        practice_marker=practice_marker,
    )


def player_truth_from_nbt(player: Mapping[str, Any]) -> PlayerTruth:
    inv: list[InventoryEntry] = []
    for e in player.get("Inventory") or []:
        if isinstance(e, Mapping) and e.get("id"):
            inv.append(InventoryEntry(slot=e.get("Slot"), item=str(e["id"]), count=int(e.get("Count", 1))))
    spawn = None
    if all(player.get(k) is not None for k in ("SpawnX", "SpawnY", "SpawnZ")):
        spawn = (float(player["SpawnX"]), float(player["SpawnY"]), float(player["SpawnZ"]))
    gtype = player.get("playerGameType")
    return PlayerTruth(
        origin=OracleOrigin.WORLD_FILES,
        uuid=uuid_from_int_array(player.get("UUID")) if player.get("UUID") is not None else None,
        dimension=normalize_dimension(player.get("Dimension")),
        pos=_triple(player.get("Pos")),
        health=float(player["Health"]) if player.get("Health") is not None else None,
        food=player.get("foodLevel"),
        game_type=GAME_TYPE_NAMES.get(int(gtype)) if gtype is not None else None,
        spawn=spawn,
        spawn_dimension=normalize_dimension(player.get("SpawnDimension")) if spawn else None,
        seen_credits=_bool(player.get("seenCredits")),
        inventory=tuple(inv),
    )


def advancements_from_json(doc: Mapping[str, Any]) -> dict[str, AdvancementTruth]:
    out: dict[str, AdvancementTruth] = {}
    for key, val in doc.items():
        if key == "DataVersion" or not isinstance(val, Mapping):
            continue
        out[key] = AdvancementTruth(
            id=key, done=bool(val.get("done", False)), criteria={str(k): str(v) for k, v in (val.get("criteria") or {}).items()}
        )
    return out


def stats_from_json(doc: Mapping[str, Any]) -> StatsTruth:
    stats = doc.get("stats") or {}
    values = {str(cat): {str(k): int(v) for k, v in (entries or {}).items()} for cat, entries in stats.items()}
    return StatsTruth(origin=OracleOrigin.WORLD_FILES, values=values, data_version=doc.get("DataVersion"))


# --- the oracle -----------------------------------------------------------------------------------------------------


class WorldFileOracle(BaseOracleSource, PrivilegedAdapter):
    """OracleSource over a saved world folder (post-run only)."""

    REQUIRED_CHANNELS = (Channel.WORLD_FILES, Channel.SEED)
    origin = OracleOrigin.WORLD_FILES

    def __init__(self, world_dir: Path | str, *tokens: CapabilityToken, player_uuid: str | None = None) -> None:
        PrivilegedAdapter.__init__(self, *tokens)
        self.world_dir = Path(world_dir)
        self.source_id = f"world:{self.world_dir.name}"
        self._player_uuid = player_uuid
        self._level: dict[str, Any] | None = None
        self._structures: dict[Dimension, list[StructureTruth]] = {}
        self._chunk_status: dict[Dimension, dict[tuple[int, int], str | None]] = {}

    # -- helpers ----------------------------------------------------------------------------------
    def features(self) -> frozenset[OracleFeature]:
        return frozenset({OracleFeature.WORLD, OracleFeature.PLAYER, OracleFeature.ADVANCEMENTS, OracleFeature.STATS, OracleFeature.STRUCTURES})

    def availability(self) -> HealthReport:
        if not (self.world_dir / "level.dat").is_file():
            return HealthReport(
                component="eval.oracle.world_files",
                availability=Availability.UNAVAILABLE,
                detail=f"no level.dat under {self.world_dir}",
            )
        return super().availability()

    def level(self) -> dict[str, Any]:
        if self._level is None:
            self._level = load_nbt_file(self.world_dir / "level.dat")
        return self._level

    def practice_marker_present(self) -> bool:
        return (self.world_dir / PRACTICE_WORLD_MARKER).exists()

    def player_uuid(self) -> str | None:
        """The single player's UUID: explicit, from level.dat ``Player``, or the only file present."""
        if self._player_uuid:
            return self._player_uuid
        data = self.level().get("Data", {})
        player = data.get("Player") if isinstance(data, Mapping) else None
        if isinstance(player, Mapping) and player.get("UUID") is not None:
            u = uuid_from_int_array(player["UUID"])
            if u:
                return u
        for sub, suffix in (("playerdata", ".dat"), ("advancements", ".json"), ("stats", ".json")):
            d = self.world_dir / sub
            if d.is_dir():
                files = sorted(p for p in d.iterdir() if p.suffix == suffix)
                if len(files) == 1:
                    return files[0].stem
        return None

    def _player_file(self, sub: str, suffix: str) -> Path:
        u = self.player_uuid()
        if u is None:
            raise WorldFileError(f"cannot determine the player UUID in {self.world_dir}")
        return self.world_dir / sub / f"{u}{suffix}"

    # -- OracleSource ---------------------------------------------------------------------------------
    async def world(self) -> WorldTruth:
        return self.world_sync()

    def world_sync(self) -> WorldTruth:
        return world_truth_from_level(self.level(), include_seed=True, practice_marker=self.practice_marker_present())

    async def player(self) -> PlayerTruth | None:
        return self.player_sync()

    def player_sync(self) -> PlayerTruth | None:
        data = self.level().get("Data", {})
        player = data.get("Player") if isinstance(data, Mapping) else None
        if isinstance(player, Mapping):
            return player_truth_from_nbt(player)
        try:
            path = self._player_file("playerdata", ".dat")
        except WorldFileError:
            return None
        if not path.is_file():
            return None
        return player_truth_from_nbt(load_nbt_file(path))

    async def advancements(self) -> dict[str, AdvancementTruth]:
        return self.advancements_sync()

    def advancements_sync(self) -> dict[str, AdvancementTruth]:
        path = self._player_file("advancements", ".json")
        if not path.is_file():
            raise WorldFileError(f"missing advancements file {path}")
        return advancements_from_json(json.loads(path.read_text(encoding="utf-8")))

    async def stats(self) -> StatsTruth:
        return self.stats_sync()

    def stats_sync(self) -> StatsTruth:
        path = self._player_file("stats", ".json")
        if not path.is_file():
            raise WorldFileError(f"missing stats file {path}")
        return stats_from_json(json.loads(path.read_text(encoding="utf-8")))

    def _scan(self, dimension: Dimension) -> None:
        found: dict[tuple[str, tuple[int, int]], StructureTruth] = {}
        statuses: dict[tuple[int, int], str | None] = {}
        rdir = self.world_dir / REGION_DIRS[dimension]
        if rdir.is_dir():
            for path in sorted(rdir.glob("r.*.*.mca")):
                region = RegionFile(path)
                for ch in region.chunks():
                    level = ch.nbt.get("Level", ch.nbt)
                    pos = _chunk_pos(level, region, ch)
                    if pos is not None:
                        status = level.get("Status") if isinstance(level, Mapping) else None
                        statuses[pos] = str(status) if status is not None else None
                    for s in structures_from_chunk(ch.nbt, dimension):
                        found.setdefault((s.kind, s.chunk), s)
        self._structures[dimension] = sorted(found.values(), key=lambda s: (s.kind, s.chunk))
        self._chunk_status[dimension] = statuses

    def scan_structures(self, dimension: Dimension) -> list[StructureTruth]:
        """Every structure start in the dimension's region files (cached)."""
        if dimension not in self._structures:
            self._scan(dimension)
        return list(self._structures[dimension])

    def chunk_statuses(self, dimension: Dimension) -> dict[tuple[int, int], str | None]:
        """Saved chunk positions of a dimension and their ``Level.Status`` (cached)."""
        if dimension not in self._chunk_status:
            self._scan(dimension)
        return dict(self._chunk_status[dimension])

    async def structures(self, query: StructureQuery) -> list[StructureTruth]:
        return filter_structures(self.scan_structures(query.dimension), query)

    async def structure_coverage(self, dimension: Dimension, center: tuple[float, float, float], radius_blocks: float) -> StructureCoverage:
        """Complete only when every chunk within ``radius_blocks`` is saved at ``structure_starts`` or later."""
        statuses = self.chunk_statuses(dimension)
        required = chunks_in_disc(center, radius_blocks)
        missing = [c for c in required if not status_has_structure_starts(statuses.get(c))]
        return StructureCoverage(
            dimension=dimension,
            center=center,
            radius_blocks=radius_blocks,
            complete=not missing,
            chunks_required=len(required),
            chunks_present=len(required) - len(missing),
            missing_sample=tuple(missing[:8]),
            detail="" if not missing else f"{len(missing)} of {len(required)} chunks not saved at structure_starts or later",
        )


def _chunk_pos(level: Any, region: RegionFile, ch: RegionChunk) -> tuple[int, int] | None:
    """Absolute chunk position: ``Level.xPos/zPos``, else region coordinates + table index."""
    if isinstance(level, Mapping) and level.get("xPos") is not None and level.get("zPos") is not None:
        return (int(level["xPos"]), int(level["zPos"]))
    if region.region_x is None or region.region_z is None:
        return None
    return (region.region_x * REGION_CHUNKS + ch.local_x, region.region_z * REGION_CHUNKS + ch.local_z)
