"""Bastion-finder field test: per-trial labels, summary metrics, both oracle sources."""

import pytest

from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode
from rsg.core.units import Dimension, Vec3, yaw_to
from rsg.eval.field_tests import (
    BastionFinderTrial,
    BearingClaim,
    FieldTestConfig,
    TrialLabel,
    run_bastion_finder_field_test,
    score_trial,
    summarize,
    trials_from_events,
)
from rsg.eval.logs import LoggedEvent
from rsg.eval.oracle import WorldFileOracle
from rsg.eval.sources import BastionType, BoundingBox, OracleOrigin, PracticeOracleSource, StructureTruth
from rsg.eval.testing import FakePracticeCaller, FixtureOracleSource, SyntheticWorld

CFG = FieldTestConfig(detection_radius_blocks=200)


def bastion(x0: int, z0: int, btype=BastionType.BRIDGE, size: int = 32) -> StructureTruth:
    return StructureTruth(
        kind="bastion_remnant", dimension=Dimension.NETHER, chunk=(x0 >> 4, z0 >> 4), bounds=BoundingBox.from_seq([x0, 30, z0, x0 + size - 1, 90, z0 + size - 1]), bastion_type=btype, origin=OracleOrigin.FIXTURE
    )


def fortress(x0: int, z0: int) -> StructureTruth:
    return StructureTruth(kind="fortress", dimension=Dimension.NETHER, chunk=(x0 >> 4, z0 >> 4), bounds=BoundingBox.from_seq([x0, 50, z0, x0 + 31, 80, z0 + 31]), origin=OracleOrigin.FIXTURE)


def trial(yaw: float | None, tid: str = "t", detected: bool | None = None) -> BastionFinderTrial:
    det = (yaw is not None) if detected is None else detected
    return BastionFinderTrial(trial_id=tid, origin=(0.0, 70.0, 0.0), claim=BearingClaim(detected=det, yaw_deg=yaw))


def test_config():
    assert CFG.bearing_tolerance_deg == 22.5 and CFG.n_required == 100
    assert FieldTestConfig.from_render_distance(12).detection_radius_blocks == 192
    assert CFG.coverage_radius_blocks == 200 + CFG.structure_margin_blocks
    with pytest.raises(ValueError):
        FieldTestConfig(detection_radius_blocks=0)


def test_true_positive_within_tolerance():
    b = bastion(-16, 100)  # centred on x = 0, due south (+Z): yaw 0
    s = score_trial(trial(10.0), [b], CFG)
    assert s.label is TrialLabel.TP and s.bearing_error_deg == pytest.approx(10.0, abs=0.5) and s.matched_bastion_type is BastionType.BRIDGE
    assert s.true_yaw_deg == pytest.approx(yaw_to(Vec3(0, 70, 0), b.anchor()))
    assert s.nearest_bastion_distance == pytest.approx(100.0)


def test_wrong_bearing_no_bastion_fn_tn():
    b = bastion(0, 100)
    assert score_trial(trial(90.0), [b], CFG).label is TrialLabel.FP_WRONG_BEARING  # pointed west
    assert score_trial(trial(-170.0), [], CFG).label is TrialLabel.FP_NO_BASTION
    assert score_trial(trial(None), [b], CFG).label is TrialLabel.FN
    assert score_trial(trial(None), [], CFG).label is TrialLabel.TN
    far = bastion(0, 1000)
    assert score_trial(trial(0.0), [far], CFG).label is TrialLabel.FP_NO_BASTION  # beyond the detection radius
    assert score_trial(trial(None, detected=True), [b], CFG).label is TrialLabel.FP_WRONG_BEARING  # "found" with no bearing


def test_any_in_range_bastion_counts_and_wraparound():
    north = bastion(-16, -132)  # yaw ~180
    east = bastion(100, -16)  # yaw -90
    s = score_trial(trial(179.0), [east, north], CFG)
    assert s.label is TrialLabel.TP and s.bearing_error_deg < 5
    s = score_trial(trial(-179.0), [north], CFG)
    assert s.label is TrialLabel.TP  # -179 and 180 are 1 degree apart


def test_fortress_confusion_and_overworld_ignored():
    b = bastion(0, 150)
    f = fortress(-140, -16)  # west: yaw ~ +90
    s = score_trial(trial(90.0), [b, f], CFG)
    assert s.label is TrialLabel.FP_WRONG_BEARING and s.pointed_at_fortress
    ow = bastion(0, 100).model_copy(update={"dimension": Dimension.OVERWORLD})
    assert score_trial(trial(0.0), [ow], CFG).label is TrialLabel.FP_NO_BASTION


def test_summary_metrics():
    b = [bastion(0, 100, BastionType.HOUSING)]
    scores = [score_trial(trial(0.0, f"tp{i}"), b, CFG) for i in range(6)]
    scores += [score_trial(trial(90.0, "wb"), b, CFG), score_trial(trial(0.0, "nb"), [], CFG), score_trial(trial(None, "fn"), b, CFG), score_trial(trial(None, "tn"), [], CFG)]
    s = summarize(scores, CFG)
    assert s.counts == {"tp": 6, "fp_no_bastion": 1, "fp_wrong_bearing": 1, "fn": 1, "tn": 1}
    assert s.precision == pytest.approx(6 / 8) and s.recall == pytest.approx(6 / 8) and s.false_positive_rate == pytest.approx(0.5)
    assert s.recall_by_type == {"housing": pytest.approx(6 / 8)}
    assert s.bearing_error["n"] == 7 and not s.published
    empty = summarize([], CFG)
    assert empty.precision is None and empty.recall is None and empty.bearing_error["median"] is None


WORLD_CFG = FieldTestConfig(detection_radius_blocks=100, structure_margin_blocks=32)
ORIGIN = (32.0, 70.0, 0.0)
COVER = 9  # chunks around chunk (2, 0): covers 132 blocks around the origin


async def test_field_test_against_world_files(tmp_path):
    rs = Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR)
    worlds = {}
    for i in range(5):
        w = SyntheticWorld(tmp_path / f"w{i}", seed=i)
        if i < 2:
            w.add_bastion((0, 6), "treasure")  # bounds x 0..63, z 96..159: south of the origin
        w.generate_area(Dimension.NETHER, (2, 0), COVER)
        if i == 3:
            del w.generated_chunks[(Dimension.NETHER, 5, 5)]  # a chunk inside R never saved
        if i == 4:
            w.generated_chunks[(Dimension.NETHER, -4, 3)] = "empty"  # saved, but structure starts never decided
        w.write()
        worlds[f"w{i}"] = w.root
    trials = [
        BastionFinderTrial(trial_id="a", world_ref="w0", origin=ORIGIN, claim=BearingClaim(detected=True, yaw_deg=2.0)),
        BastionFinderTrial(trial_id="b", world_ref="w1", origin=ORIGIN, claim=BearingClaim(detected=False)),
        BastionFinderTrial(trial_id="c", world_ref="w2", origin=ORIGIN, claim=BearingClaim(detected=False)),
        BastionFinderTrial(trial_id="d", world_ref="missing", origin=(0.0, 70.0, 0.0), claim=BearingClaim(detected=False)),
        BastionFinderTrial(trial_id="e", world_ref="w3", origin=ORIGIN, claim=BearingClaim(detected=False)),
        BastionFinderTrial(trial_id="f", world_ref="w4", origin=ORIGIN, claim=BearingClaim(detected=True, yaw_deg=0.0)),
    ]

    def resolve(t: BastionFinderTrial):
        if t.world_ref not in worlds:
            raise FileNotFoundError(t.world_ref)
        return WorldFileOracle(worlds[t.world_ref], rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED))

    res = await run_bastion_finder_field_test(trials, resolve, WORLD_CFG)
    labels = {s.trial_id: s.label for s in res.scores}
    assert labels == {"a": TrialLabel.TP, "b": TrialLabel.FN, "c": TrialLabel.TN}
    assert "d" in res.summary.unscored and not res.summary.published
    # absence of a bastion is never scored from missing chunks (would have been TN / FP_NO_BASTION)
    assert "incomplete chunk coverage" in res.summary.unscored["e"] and "incomplete chunk coverage" in res.summary.unscored["f"]
    assert res.summary.oracle_origins == ("world_files",)
    assert res.summary.recall_by_type == {"treasure": 0.5}
    with pytest.raises(ValueError):
        await run_bastion_finder_field_test([trials[0], trials[0]], resolve, WORLD_CFG)


async def test_world_file_coverage_without_generated_chunks(tmp_path):
    rs = Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR)
    w = SyntheticWorld(tmp_path / "w")
    w.add_bastion((0, 6), "treasure")  # only the structure's own chunk is saved
    w.write()
    oracle = WorldFileOracle(w.root, rs.require(Channel.WORLD_FILES), rs.require(Channel.SEED))
    cov = await oracle.structure_coverage(Dimension.NETHER, ORIGIN, 132.0)
    assert not cov.complete and cov.chunks_present == 1 and cov.chunks_required > 200  # only the bastion start chunk
    assert (0, 6) in oracle.chunk_statuses(Dimension.NETHER)
    res = await run_bastion_finder_field_test([BastionFinderTrial(trial_id="x", world_ref="w", origin=ORIGIN, claim=BearingClaim(detected=False))], lambda t: oracle, WORLD_CFG)
    assert res.scores == () and "x" in res.summary.unscored


def _practice(op: str, struct: dict, **kw) -> PracticeOracleSource:
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    return PracticeOracleSource(FakePracticeCaller({op: {"structures": [struct]}}), rs.require(Channel.MINEFLAYER_STATE_FULL), **kw)


STABLES = {"kind": "bastion_remnant", "dimension": "minecraft:the_nether", "chunk": [6, 0], "bounds": [96, 30, -16, 127, 90, 15], "bastion_type": "stables"}


async def test_field_test_against_practice_oracle_and_async_resolver():
    src = _practice("structures.locate", STABLES, locate=True)

    async def resolve(t):
        return src

    trials = [BastionFinderTrial(trial_id=str(i), origin=(0.0, 70.0, 0.0), claim=BearingClaim(detected=True, yaw_deg=-90.0 + i)) for i in range(100)]
    res = await run_bastion_finder_field_test(trials, resolve, CFG)
    assert res.summary.counts["tp"] == 23 and res.summary.counts["fp_wrong_bearing"] == 77  # error <= 22.5 for i in 0..22
    assert res.summary.published and res.summary.seeds == 100 and res.summary.recall_by_type == {"stables": pytest.approx(0.23)}


async def test_practice_state_structures_is_not_exhaustive():
    src = _practice("state.structures", STABLES)
    res = await run_bastion_finder_field_test([trial(0.0)], lambda t: src, CFG)
    assert res.scores == () and "OracleFeatureUnavailable" in res.summary.unscored["t"]


async def test_published_counts_seeds_not_trials():
    src = _practice("structures.locate", STABLES, locate=True)
    trials = [BastionFinderTrial(trial_id=f"t{i}", run_id=f"run{i % 10}", origin=(0.0, 70.0, 0.0), claim=BearingClaim(detected=True, yaw_deg=-90.0 + (i // 10))) for i in range(100)]
    res = await run_bastion_finder_field_test(trials, lambda t: src, CFG)
    s = res.summary
    assert not s.published and s.seeds == 10 and s.n == 10 and s.n_claims == 100
    assert sum(s.counts.values()) == 10 and sum(s.claim_counts.values()) == 100
    assert s.counts["tp"] == 10  # the first claim of each seed (yaw -90) is a hit


async def test_fixture_without_structures_is_unscored():
    res = await run_bastion_finder_field_test([trial(0.0)], lambda t: FixtureOracleSource(), CFG)
    assert res.scores == () and "OracleFeatureUnavailable" in res.summary.unscored["t"]


def test_trials_from_events():
    evs = [
        LoggedEvent(kind="nether.bastion_bearing", seq=1, tick=2400, data={"origin": [1, 70, 2], "yaw": 45.5, "method": "combined", "confidence": 0.8}),
        LoggedEvent(kind="nether.bastion_bearing", seq=2, data={"position": [5, 70, 5], "bearing_deg": None}),
        LoggedEvent(kind="nether.bastion_bearing", seq=3, data={"yaw": 3}),  # no position: skipped
        LoggedEvent(kind="phase_changed", seq=4, data={"new": "pearls"}),
    ]
    out = trials_from_events(evs, run_id="r1", world_ref="w")
    assert len(out) == 2
    assert out[0].claim.detected and out[0].claim.yaw_deg == 45.5 and out[0].claim.method == "combined" and out[0].igt_seconds == 120.0
    assert not out[1].claim.detected and out[1].origin == (5.0, 70.0, 5.0) and out[1].trial_id == "r1#1"
