"""NetherSignals: events -> the extras the gates and the supervisor read (payload contracts)."""

from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view, ok
from rsg.core.units import Dimension, Vec3
from rsg.gates import predicates as gp
from rsg.gates.signals import BlazeBunker
from rsg.skills.nether.events import BarterProgress, BastionClassified, BunkerBuilt, BunkerLeft, GoldMined, SearchProgress
from rsg.skills.nether.signals import EXTRA_BASTION_GOLD, EXTRA_BASTION_TYPE, EXTRA_BLAZE_BUNKER, EXTRA_SEARCH_PROGRESS, NetherSignals
from rsg.supervisor.signals import BastionGold, NetherSearch

STAMP = Stamp(tick=10, wall=0.5)


def bunker_event(**kw):
    base = dict(skill="nether.spawner_bunker", dimension="minecraft:the_nether", spawner=(100, 50, 0), fight_cell=(95, 50, 0), nook=(95, 50, 1), window=(97, 51, 0), doorway_width_blocks=1, doorway_height_blocks=1.0, spawner_distance_blocks=2.0, placed=27)
    base.update(kw)
    return BunkerBuilt(**base)


def test_bunker_signal_only_inside_the_cells():
    sig = NetherSignals()
    assert sig.readings(Vec3(95.5, 50, 0.5), Dimension.NETHER, STAMP) == {}
    sig.on_event(bunker_event())
    inside = sig.readings(Vec3(95.5, 50, 0.5), Dimension.NETHER, STAMP)[EXTRA_BLAZE_BUNKER]
    assert inside.provenance is Provenance.CALCULATED
    payload = BlazeBunker.model_validate(inside.value)
    assert payload.in_bunker and payload.doorway_width_blocks == 1 and payload.spawner_distance_blocks == 2.0
    nook = sig.readings(Vec3(95.5, 50, 1.5), Dimension.NETHER, STAMP)[EXTRA_BLAZE_BUNKER].value
    assert nook["in_bunker"]
    outside = sig.readings(Vec3(90.5, 50, 0.5), Dimension.NETHER, STAMP)[EXTRA_BLAZE_BUNKER].value
    assert outside["in_bunker"] is False
    assert sig.readings(Vec3(95.5, 50, 0.5), Dimension.OVERWORLD, STAMP) == {}
    sig.on_event(BunkerLeft(skill="nether.spawner_bunker", dimension="minecraft:the_nether", fight_cell=(95, 50, 0)))
    assert sig.readings(Vec3(95.5, 50, 0.5), Dimension.NETHER, STAMP)[EXTRA_BLAZE_BUNKER].value["in_bunker"] is False


def test_bunker_signal_verifies_the_gate():
    sig = NetherSignals()
    sig.on_event(bunker_event())
    extras = sig.readings(Vec3(95.5, 50, 0.5), Dimension.NETHER, STAMP)
    view = make_view(RunMode.OFFLINE_SIM, extras=extras)
    args = {"wither_skeleton_height": 2.4, "max_doorway_width_blocks": 1, "spawner_min_distance_blocks": 1.0, "spawner_max_distance_blocks": 2.0, "min_confidence": 0.8}
    assert gp.not_in_blaze_bunker(view, args) is False
    far = sig.readings(Vec3(80.5, 50, 0.5), Dimension.NETHER, STAMP)
    assert gp.not_in_blaze_bunker(make_view(RunMode.OFFLINE_SIM, extras=far), args) is True


def test_bastion_type_published_only_when_confident():
    sig = NetherSignals()
    sig.on_event(BastionClassified(skill="nether.bastion_classify", bastion_type="unknown", confident=False, rampart_count=2, has_bridge=False, candidates=("housing", "treasure")))
    assert EXTRA_BASTION_TYPE not in sig.readings(None, None, STAMP)
    sig.on_event(BastionClassified(skill="nether.bastion_classify", bastion_type="stables", confident=True, rampart_count=3, has_bridge=False))
    r = sig.readings(None, None, STAMP)[EXTRA_BASTION_TYPE]
    assert r.value == "stables"
    view = make_view(RunMode.OFFLINE_SIM, extras={EXTRA_BASTION_TYPE: r})
    assert gp.bastion_is_stables(view, {"bastion_types": ["bridge", "housing", "treasure", "stables"], "min_confidence": 0.8}) is True
    sig.on_event(BastionClassified(skill="nether.bastion_classify", bastion_type="bridge", confident=True, rampart_count=2, has_bridge=True))
    view = make_view(RunMode.OFFLINE_SIM, extras=sig.readings(None, None, STAMP))
    assert gp.bastion_is_stables(view, {"bastion_types": ["bridge", "housing", "treasure", "stables"], "min_confidence": 0.8}) is False


def test_search_and_gold_payloads_match_the_supervisor_models():
    sig = NetherSignals()
    sig.on_event(SearchProgress(skill="nether.structure_search", quadrants_searched=4, probe_points=9, exhausted=True))
    sig.on_event(GoldMined(skill="nether.bridge_chalice", source="chalice", gold_blocks=16, nuggets=0, ingots_remaining_est=0, exhausted=True))
    rs = sig.readings(None, None, STAMP)
    assert NetherSearch.model_validate(rs[EXTRA_SEARCH_PROGRESS].value).exhausted
    assert BastionGold.model_validate(rs[EXTRA_BASTION_GOLD].value).exhausted
    sig2 = NetherSignals()
    sig2.on_event(BarterProgress(skill="nether.booth_barter", ingots_dropped=0, ingots_total=100, admiring_seen=20, pearls_known=8, gold_left=0, exhausted=True))
    assert BastionGold.model_validate(sig2.readings(None, None, STAMP)[EXTRA_BASTION_GOLD].value).exhausted


def test_readings_for_a_view_and_bus_attachment():
    from rsg.core.events import EventBus

    bus = EventBus(run_id="t")
    sig = NetherSignals()
    sig.attach(bus)
    bus.publish(bunker_event())
    view = make_view(RunMode.OFFLINE_SIM, position=ok(Vec3(95.5, 50, 0.5)), dimension=ok(Dimension.NETHER))
    assert sig.readings_for(view)[EXTRA_BLAZE_BUNKER].value["in_bunker"]
