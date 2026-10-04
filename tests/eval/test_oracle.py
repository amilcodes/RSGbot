"""Post-run world-file oracle against synthetic NBT fixtures written with nbtlib."""

import gzip
import json

import pytest

from rsg.core.errors import CapabilityError, PrivilegedChannelForbidden
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.core.units import Dimension
from rsg.eval.errors import OracleFeatureUnavailable, WorldFileError
from rsg.eval.field_tests import bastion_types_match_facts
from rsg.eval.oracle import RegionFile, WorldFileOracle, plain, structures_from_chunk, uuid_from_int_array
from rsg.eval.sources import BastionType, OracleFeature, OracleSource, StructureKind, StructureQuery
from rsg.eval.testing import PLAYER_UUID, SyntheticWorld


def postrun() -> Ruleset:
    return Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR, run_id="r1")


def oracle_for(path) -> WorldFileOracle:
    rs = postrun()
    return WorldFileOracle(path, rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED))


@pytest.fixture
def world(tmp_path):
    w = SyntheticWorld(tmp_path / "world").completed_run(deaths=2, play_ticks=60_000)
    w.add_bastion((10, -5), "housing").add_bastion((-30, 12), "bridge").add_bastion((3, 3), "stables").add_bastion((-2, -40), "treasure")
    w.add_fortress((20, 3))
    w.add_structure(Dimension.NETHER, "bastion_remnant", (64, 64), invalid=True)
    w.add_stronghold((90, -50), (1440, 20, -800, 1450, 30, -790))
    w.inventory = [(0, "minecraft:ender_eye", 2), (1, "minecraft:bow", 1)]
    w.spawn = (100, 64, -20)
    return w.write()


async def test_level_dat_truth(world):
    o = oracle_for(world)
    w = await o.world()
    assert w.seed == 1234567890123 and w.version_name == "1.16.1" and w.data_version == 2567
    assert w.difficulty == "easy" and w.allow_commands is False and w.game_type == "survival"
    assert w.hardcore is False and w.game_rule_bool("keepInventory") is False
    assert w.dragon_killed is True and w.dragon_previously_killed is True and w.exit_portal == (0.0, 64.0, 0.0)
    assert w.practice_marker is False and w.time_ticks == 36_000


async def test_player_advancements_stats(world):
    o = oracle_for(world)
    p = await o.player()
    assert p.uuid == PLAYER_UUID and p.seen_credits is True and p.dimension is Dimension.OVERWORLD
    assert p.count("ender_eye") == 2 and p.spawn == (100.0, 64.0, -20.0)
    adv = await o.advancements()
    assert adv["minecraft:end/kill_dragon"].done
    assert "DataVersion" not in adv
    st = await o.stats()
    assert st.custom("deaths") == 2 and st.custom("minecraft:play_one_minute") == 60_000
    assert st.get("minecraft:custom", "leave_game") == 0 and st.custom("nonexistent") is None


async def test_structures_scan_types_bounds_and_invalid(world):
    o = oracle_for(world)
    nether = await o.structures(StructureQuery(kinds=("bastion_remnant",), dimension=Dimension.NETHER))
    types = {s.chunk: s.bastion_type for s in nether}
    assert types == {(10, -5): BastionType.HOUSING, (-30, 12): BastionType.BRIDGE, (3, 3): BastionType.STABLES, (-2, -40): BastionType.TREASURE}
    assert all(s.start_template.startswith("minecraft:bastion/") for s in nether)
    near = await o.structures(StructureQuery(kinds=("bastion_remnant", "fortress"), dimension=Dimension.NETHER, center=(0, 64, 0), radius_blocks=200, max_results=2))
    assert [s.chunk for s in near] == [(3, 3), (10, -5)]
    forts = await o.structures(StructureQuery(kinds=("fortress",), dimension=Dimension.NETHER))
    assert forts[0].bastion_type is None and forts[0].bounds.min_x == 320
    sh = await o.structures(StructureQuery(kinds=(StructureKind.STRONGHOLD.value,), dimension=Dimension.OVERWORLD))
    assert sh[0].portal_room.min_x == 1440 and sh[0].starter_staircase_chunk == (90, -50)
    assert await o.structures(StructureQuery(kinds=("fortress",), dimension=Dimension.END)) == []


def test_oracle_requires_postrun_tokens(world):
    agent = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="r1")
    with pytest.raises(PrivilegedChannelForbidden):
        agent.require(Channel.WORLD_FILES)
    during = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="r1", role=ProcessRole.EVALUATOR)
    with pytest.raises(PrivilegedChannelForbidden):
        during.require(Channel.WORLD_FILES)
    rs = postrun()
    with pytest.raises(CapabilityError):
        WorldFileOracle(world, rs.require(Channel.WORLD_FILES))  # SEED token missing
    teacher = Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER)
    with pytest.raises(PrivilegedChannelForbidden):
        teacher.require(Channel.SEED)
    # a token from another ruleset is refused once a ruleset is installed
    install_ruleset(Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR, run_id="other"))
    with pytest.raises(CapabilityError):
        WorldFileOracle(world, rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED))


def test_validator_may_read_world_files(world):
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    o = WorldFileOracle(world, rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED))
    assert isinstance(o, OracleSource)
    assert OracleFeature.STRUCTURES in o.features() and OracleFeature.EYE_TARGET not in o.features()


async def test_unsupported_feature_raises(world):
    o = oracle_for(world)
    with pytest.raises(OracleFeatureUnavailable):
        await o.eye_target()
    with pytest.raises(OracleFeatureUnavailable):
        await o.dragon()


async def test_legacy_layouts_and_playerdata_fallback(tmp_path):
    w = SyntheticWorld(tmp_path / "w", legacy_seed=True, legacy_dragon=True, dragon_killed=False, player_in_level=False, difficulty=2, allow_commands=True, keep_inventory=True, practice_marker=True, chunk_compression=1)
    w.add_fortress((1, 1))
    w.write()
    o = oracle_for(w.root)
    t = await o.world()
    assert t.seed == w.seed and t.dragon_killed is False and t.difficulty == "normal"
    assert t.allow_commands is True and t.game_rule_bool("keepInventory") is True and t.practice_marker is True
    p = await o.player()
    assert p is not None and p.uuid == PLAYER_UUID
    assert len(await o.structures(StructureQuery(kinds=("fortress",), dimension=Dimension.NETHER))) == 1


async def test_uncompressed_chunks(tmp_path):
    w = SyntheticWorld(tmp_path / "w", chunk_compression=3)
    w.add_bastion((0, 0), "bridge")
    w.write()
    s = await oracle_for(w.root).structures(StructureQuery(kinds=("bastion_remnant",), dimension=Dimension.NETHER))
    assert s[0].bastion_type is BastionType.BRIDGE


def test_missing_and_malformed_files(tmp_path):
    o = oracle_for(tmp_path / "nothing")
    assert o.availability().availability.value == "unavailable"
    with pytest.raises(WorldFileError):
        o.world_sync()
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "level.dat").write_bytes(b"not nbt at all")
    with pytest.raises(WorldFileError):
        oracle_for(tmp_path / "bad").world_sync()
    # a region whose location table points past the end of the file
    rdir = tmp_path / "bad" / "DIM-1" / "region"
    rdir.mkdir(parents=True)
    header = bytearray(8192)
    header[0:3] = (50).to_bytes(3, "big")
    header[3] = 1
    (rdir / "r.0.0.mca").write_bytes(bytes(header))
    with pytest.raises(WorldFileError):
        list(RegionFile(rdir / "r.0.0.mca").chunks())


def test_region_name_and_short_file(tmp_path):
    p = tmp_path / "r.-1.2.mca"
    p.write_bytes(b"")
    r = RegionFile(p)
    assert (r.region_x, r.region_z) == (-1, 2)
    assert list(r.chunks()) == []


def test_structures_from_chunk_tolerates_shapes():
    chunk = {
        "Level": {
            "xPos": 4,
            "zPos": -2,
            "Structures": {
                "Starts": {
                    "fortress": {"id": "Fortress", "Children": [{"id": "minecraft:nebs", "BB": [64, 50, -32, 80, 60, -20]}, {"id": "minecraft:nece", "BB": [60, 48, -40, 70, 58, -30]}]},
                    "mineshaft": {"id": "INVALID"},
                    "bastion_remnant": {"id": "bastion_remnant", "ChunkX": 4, "ChunkZ": -2, "BB": [1, 2, 3], "Children": []},
                }
            },
        }
    }
    out = {s.kind: s for s in structures_from_chunk(chunk, Dimension.NETHER)}
    assert set(out) == {"fortress", "bastion_remnant"}
    assert out["fortress"].chunk == (4, -2)
    assert out["fortress"].bounds.min_x == 60 and out["fortress"].bounds.max_x == 80  # union of children
    assert out["bastion_remnant"].bounds is None and out["bastion_remnant"].bastion_type is BastionType.UNKNOWN


def test_uuid_and_plain_helpers():
    assert uuid_from_int_array([0, 0, 0, 1]) == "00000000-0000-0000-0000-000000000001"
    assert uuid_from_int_array([1, 2]) is None
    assert uuid_from_int_array(None) is None
    import nbtlib

    assert plain(nbtlib.Compound({"a": nbtlib.IntArray([1, 2]), "b": nbtlib.List[nbtlib.String](["x"])})) == {"a": [1, 2], "b": ["x"]}


def test_bastion_type_enum_matches_fact():
    assert bastion_types_match_facts(FactBase.load_core())


def test_explicit_player_uuid_and_ambiguous(tmp_path):
    w = SyntheticWorld(tmp_path / "w", player_in_level=False)
    w.write()
    rs = postrun()
    o = WorldFileOracle(w.root, rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED), player_uuid=PLAYER_UUID)
    assert o.stats_sync().values == {}
    (w.root / "stats" / "00000000-0000-0000-0000-000000000009.json").write_text(json.dumps({"stats": {}}))
    (w.root / "advancements" / "00000000-0000-0000-0000-000000000009.json").write_text("{}")
    (w.root / "playerdata" / "00000000-0000-0000-0000-000000000009.dat").write_bytes(gzip.compress(b""))
    assert oracle_for(w.root).player_uuid() is None
    with pytest.raises(WorldFileError):
        oracle_for(w.root).stats_sync()


async def test_worldgen_settings_read_from_level_dat(world, tmp_path):
    t = await oracle_for(world).world()
    assert t.generate_features is True and t.bonus_chest is False
    assert t.overworld_generator_type == "minecraft:noise" and t.overworld_generator_settings == "minecraft:overworld"
    assert t.large_biomes is False and t.overworld_biome_source == "minecraft:vanilla_layered"
    odd = SyntheticWorld(tmp_path / "odd", bonus_chest=True, generate_features=False, generator_settings="minecraft:amplified", large_biomes=True, version_name="1.16.5")
    odd.write()
    t2 = await oracle_for(odd.root).world()
    assert t2.bonus_chest is True and t2.generate_features is False and t2.overworld_generator_settings == "minecraft:amplified"
    assert t2.large_biomes is True and t2.version_name == "1.16.5"
    flat = SyntheticWorld(tmp_path / "flat", generator_type="minecraft:flat")
    flat.write()
    t3 = await oracle_for(flat.root).world()
    assert t3.overworld_generator_type == "minecraft:flat" and t3.overworld_generator_settings is None
    legacy = SyntheticWorld(tmp_path / "legacy", legacy_seed=True)
    legacy.write()
    t4 = await oracle_for(legacy.root).world()
    assert t4.overworld_generator_type is None and t4.bonus_chest is None  # unknown, never assumed default


def test_legacy_generator_name():
    from rsg.eval.oracle import world_truth_from_level

    t = world_truth_from_level({"Data": {"generatorName": "largeBiomes", "MapFeatures": 1}}, include_seed=False, practice_marker=False)
    assert t.large_biomes is True and t.overworld_generator_type == "minecraft:noise" and t.generate_features is True


async def test_chunk_coverage_and_statuses(tmp_path):
    from rsg.eval.oracle import status_has_structure_starts

    w = SyntheticWorld(tmp_path / "w").generate_area(Dimension.NETHER, (0, 0), 3)
    w.generated_chunks[(Dimension.NETHER, 1, 1)] = "minecraft:structure_starts"
    w.generated_chunks[(Dimension.NETHER, -1, 0)] = "empty"
    w.generate_area(Dimension.NETHER, (-40, 0), 1)  # another region file (r.-2.0)
    w.write()
    o = oracle_for(w.root)
    st = o.chunk_statuses(Dimension.NETHER)
    assert st[(1, 1)] == "minecraft:structure_starts" and st[(-1, 0)] == "empty" and (-40, 0) in st
    assert status_has_structure_starts("minecraft:full") and status_has_structure_starts("features") and not status_has_structure_starts("empty") and not status_has_structure_starts(None)
    full = await o.structure_coverage(Dimension.NETHER, (40.0, 64.0, 40.0), 16.0)
    assert full.complete and full.chunks_required == full.chunks_present
    holed = await o.structure_coverage(Dimension.NETHER, (0.0, 64.0, 0.0), 40.0)
    assert not holed.complete and (-1, 0) in holed.missing_sample
    far = await o.structure_coverage(Dimension.NETHER, (2000.0, 64.0, 0.0), 10.0)
    assert not far.complete and far.chunks_present == 0
