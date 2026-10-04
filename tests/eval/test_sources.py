"""The pluggable OracleSource interface: practice-mod adapter, fixtures, filtering."""

import pytest

from rsg.core.errors import CapabilityError, NotConfigured, PrivilegedChannelForbidden
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.core.units import Dimension, Vec3
from rsg.eval.errors import OracleFeatureUnavailable
from rsg.eval.sources import (
    BastionType,
    BoundingBox,
    OracleFeature,
    OracleOrigin,
    OracleSource,
    PracticeOracleCaller,
    PracticeOracleSource,
    ScenarioOutcome,
    StructureQuery,
    StructureTruth,
    bastion_type_from_template,
    filter_structures,
    normalize_dimension,
    normalize_structure_kind,
    practice_structure_from_json,
)
from rsg.eval.testing import FakePracticeCaller, FixtureOracleSource

STRUCT = {
    "kind": "bastion_remnant",
    "dimension": "minecraft:the_nether",
    "chunk": [12, -7],
    "start_pos": [192, 0, -112],
    "bounds": [176, 30, -130, 240, 90, -60],
    "bastion_type": "bridge",
    "start_template": "minecraft:bastion/bridge/starting_pieces/entrance_base",
    "starter_staircase_chunk": None,
    "portal_room": None,
    "distance": 245.3,
}
FORT = {"kind": "fortress", "dimension": "minecraft:the_nether", "chunk": [-33, 4], "bounds": [-530, 48, 60, -450, 90, 140]}
WORLD = {
    "server_tick": 1234,
    "world_time": 5678,
    "day_time": 5678,
    "difficulty": "easy",
    "difficulty_locked": False,
    "cheats_allowed": True,
    "hardcore": False,
    "seed": 123456789,
    "level_name": "practice",
    "game_rules": {"keepInventory": False, "doMobSpawning": True},
}
PLAYER = {
    "name": "Dev",
    "uuid": "u-1",
    "dimension": "minecraft:the_nether",
    "pos": [12.5, 64.0, -3.2],
    "health": 18.0,
    "food": 20,
    "gamemode": "survival",
    "spawn_point": {"pos": [10, 64, -2], "dimension": "minecraft:overworld", "forced": False},
    "inventory": [{"slot": 0, "item": "minecraft:ender_pearl", "count": 12}],
    "armor_slots": {"feet": {"item": "minecraft:golden_boots", "count": 1}},
    "offhand": {"item": "minecraft:shield", "count": 1},
}
SCEN = {
    "schema": "rsg-practice/scenario-record@1",
    "run_id": "sc-1",
    "scenario": "fortress.blaze_bunker",
    "phase": "fortress",
    "variant": 2,
    "kit": "fortress",
    "params": {"trial": 3},
    "outcome": "success",
    "start_server_tick": 4000,
    "duration_igt_ticks": 2400,
    "stats": {"deaths": 0, "damage_taken": 3.5},
    "fact_ids": ["V03"],
}


def validator() -> Ruleset:
    return Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)


def practice(caller, *, seed: bool = True) -> PracticeOracleSource:
    rs = validator()
    toks = [rs.require(Channel.MINEFLAYER_STATE_FULL)] + ([rs.require(Channel.SEED)] if seed else [])
    return PracticeOracleSource(caller, *toks)


def responses():
    return {
        "state.world": WORLD,
        "state.player": PLAYER,
        "state.structures": lambda **a: {"structures": [STRUCT, FORT]},
        "state.eye_target": {"from": [100.5, 70, 20.5], "target": [1416, 0, -840], "chunk_offset": [8, 8], "sinks": False, "stronghold_found": True},
        "state.dragon": {"end_loaded": True, "dragon_alive": True, "phase": "sitting_scanning", "health": 120.0, "crystals_alive": 0, "fight": {"dragon_killed": False, "exit_portal": None}},
        "scenario.status": SCEN,
    }


async def test_practice_adapter_maps_every_op():
    fake = FakePracticeCaller(responses())
    assert isinstance(fake, PracticeOracleCaller)
    src = practice(fake)
    assert isinstance(src, OracleSource) and src.origin is OracleOrigin.PRACTICE_MOD
    w = await src.world()
    assert w.seed == 123456789 and w.allow_commands is True and w.game_rule_bool("keepInventory") is False and w.difficulty == "easy"
    p = await src.player()
    assert p.dimension is Dimension.NETHER and p.count("ender_pearl") == 12 and p.count("golden_boots") == 1 and p.count("shield") == 1
    assert p.spawn_dimension is Dimension.OVERWORLD and p.game_type == "survival"
    found = await src.structures(StructureQuery(kinds=("bastion_remnant", "fortress"), dimension=Dimension.NETHER, center=(0, 64, 0), radius_blocks=300, max_results=5))
    assert [s.kind for s in found] == ["bastion_remnant"]  # fortress lies beyond 300 blocks
    assert found[0].bastion_type is BastionType.BRIDGE and found[0].origin is OracleOrigin.PRACTICE_MOD
    op, args = fake.calls[2]
    assert op == "state.structures" and args["radius_chunks"] == 20 and args["from"] == [0, 64, 0] and args["dimension"] == "minecraft:the_nether"
    eye = await src.eye_target((100.5, 70, 20.5))
    assert eye.target == (1416.0, 0.0, -840.0) and eye.chunk_offset == (8, 8) and eye.found
    d = await src.dragon()
    assert d.phase == "sitting_scanning" and d.crystals_alive == 0 and d.killed is False
    rec = await src.scenario_record("sc-1")
    assert rec.outcome is ScenarioOutcome.SUCCESS and rec.params["trial"] == 3 and rec.deaths == 0
    assert await src.scenario_record("other-run") is None
    assert OracleFeature.ADVANCEMENTS not in src.features()
    with pytest.raises(OracleFeatureUnavailable):
        await src.advancements()
    with pytest.raises(OracleFeatureUnavailable):
        await src.stats()


async def test_seed_withheld_without_seed_token():
    src = practice(FakePracticeCaller(responses()), seed=False)
    assert (await src.world()).seed is None


async def test_practice_adapter_fails_closed_without_client():
    src = practice(None)
    assert src.availability().availability.value == "not_configured"
    with pytest.raises(NotConfigured):
        await src.world()


async def test_practice_errors_propagate():
    src = practice(FakePracticeCaller({}))
    with pytest.raises(RuntimeError):
        await src.dragon()


def test_practice_adapter_refused_in_ruleset_and_postrun():
    for rs in (Ruleset.ruleset_run(TimingTier.PAUSE), Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR)):
        with pytest.raises(PrivilegedChannelForbidden):
            rs.require(Channel.MINEFLAYER_STATE_FULL)


def test_structure_conversion_edge_cases():
    assert practice_structure_from_json({**STRUCT, "dimension": "minecraft:overworld_caves"}) is None
    s = practice_structure_from_json({**STRUCT, "bastion_type": None, "start_template": "minecraft:bastion/units/air_base"})
    assert s.bastion_type is BastionType.HOUSING
    s = practice_structure_from_json({**STRUCT, "bastion_type": "weird"})
    assert s.bastion_type is BastionType.UNKNOWN
    sh = practice_structure_from_json({"kind": "minecraft:stronghold", "dimension": "overworld", "chunk": [88, -53], "portal_room": [1400, 20, -850, 1410, 30, -840], "starter_staircase_chunk": [88, -53]})
    assert sh.kind == "stronghold" and sh.portal_room.max_x == 1410 and sh.starter_staircase_chunk == (88, -53)


def test_helpers():
    assert bastion_type_from_template("minecraft:bastion/hoglin_stable/x") is BastionType.STABLES
    assert bastion_type_from_template("bastion/treasure/x") is BastionType.TREASURE
    assert bastion_type_from_template(None) is BastionType.UNKNOWN
    assert normalize_structure_kind("minecraft:Fortress") == "fortress"
    assert normalize_dimension(-1) is Dimension.NETHER and normalize_dimension("the_end") is Dimension.END
    assert normalize_dimension("1") is Dimension.END and normalize_dimension("bogus") is None and normalize_dimension(None) is None
    bb = BoundingBox.from_seq([10, 0, 10, 0, 5, 0])
    assert (bb.min_x, bb.max_x) == (0, 10)
    assert bb.horizontal_distance_to(Vec3(5, 0, 5)) == 0
    assert bb.horizontal_distance_to(Vec3(14, 0, 5)) == pytest.approx(3.0)
    with pytest.raises(ValueError):
        BoundingBox.from_seq([1, 2])


def test_filter_structures_and_anchor():
    a = StructureTruth(kind="fortress", dimension=Dimension.NETHER, chunk=(0, 0), origin=OracleOrigin.FIXTURE)
    b = StructureTruth(kind="fortress", dimension=Dimension.NETHER, chunk=(10, 0), origin=OracleOrigin.FIXTURE)
    c = StructureTruth(kind="bastion_remnant", dimension=Dimension.NETHER, chunk=(1, 0), origin=OracleOrigin.FIXTURE)
    d = StructureTruth(kind="fortress", dimension=Dimension.OVERWORLD, chunk=(0, 0), origin=OracleOrigin.FIXTURE)
    assert (a.anchor().x, a.anchor().z) == (8.0, 8.0)  # chunk centre; y is not used for bearings
    q = StructureQuery(kinds=("minecraft:fortress",), dimension=Dimension.NETHER, center=(100, 64, 8), radius_blocks=100)
    assert filter_structures([a, b, c, d], q) == [b, a]
    assert filter_structures([a, b, c, d], StructureQuery(kinds=(), dimension=Dimension.NETHER)) == [a, c, b]


async def test_fixture_source_features():
    src = FixtureOracleSource(structures=[])
    assert src.features() == frozenset({OracleFeature.STRUCTURES})
    with pytest.raises(OracleFeatureUnavailable):
        await src.world()
    with pytest.raises(OracleFeatureUnavailable):
        await src.scenario_record()


def test_seed_token_is_verified_against_the_installed_ruleset():
    """A REHEARSAL EVALUATOR holds MINEFLAYER_STATE_FULL but not SEED; a SEED token minted elsewhere is refused."""
    rehearsal = Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.EVALUATOR, run_id="r1")
    install_ruleset(rehearsal)
    foreign_seed = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR).require(Channel.SEED)
    with pytest.raises(CapabilityError):
        PracticeOracleSource(FakePracticeCaller({}), rehearsal.require(Channel.MINEFLAYER_STATE_FULL), foreign_seed)
    src = PracticeOracleSource(FakePracticeCaller({"state.world": {"seed": 5}}), rehearsal.require(Channel.MINEFLAYER_STATE_FULL))
    assert src._seed_ok is False


async def test_structure_coverage_by_source_kind():
    from rsg.eval.sources import chunks_in_disc

    fixture = FixtureOracleSource(structures=[])
    cov = await fixture.structure_coverage(Dimension.NETHER, (0.0, 0.0, 0.0), 100.0)
    assert cov.complete and cov.chunks_required is None
    with pytest.raises(OracleFeatureUnavailable):
        await FixtureOracleSource().structure_coverage(Dimension.NETHER, (0.0, 0.0, 0.0), 100.0)
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    fake = FakePracticeCaller({"structures.locate": {"structures": [STRUCT]}, "state.structures": {"structures": []}})
    live = PracticeOracleSource(fake, rs.require(Channel.MINEFLAYER_STATE_FULL))
    with pytest.raises(OracleFeatureUnavailable):
        await live.structure_coverage(Dimension.NETHER, (0.0, 0.0, 0.0), 100.0)
    loc = PracticeOracleSource(fake, rs.require(Channel.MINEFLAYER_STATE_FULL), locate=True)
    assert (await loc.structure_coverage(Dimension.NETHER, (0.0, 0.0, 0.0), 100.0)).complete
    await loc.structures(StructureQuery(kinds=("bastion_remnant",), dimension=Dimension.NETHER, center=(0, 0, 0), radius_blocks=100))
    assert fake.calls[-1][0] == "structures.locate" and fake.calls[-1][1]["radius_chunks"] == 8
    assert chunks_in_disc((8.0, 0.0, 8.0), 7.9) == [(0, 0)]
    assert sorted(chunks_in_disc((8.0, 0.0, 8.0), 8.0)) == [(0, 0), (0, 1), (1, 0)]  # touching counts
    ring = chunks_in_disc((0.0, 0.0, 0.0), 16.0)
    assert len(ring) == 8 and (1, 1) not in ring and (-1, -1) in ring  # the far corner chunk is 22.6 blocks away
