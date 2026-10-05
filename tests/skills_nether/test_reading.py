"""The overlay and detector readers (pure): counter, pie chart, bastion type, sight timing, piglins."""

import pytest

from rsg.core.observation import Detection, F3Readout, PieChart, PieEntry
from rsg.skills.nether.reading import (
    CounterClass,
    SightTracker,
    classify_bastion,
    classify_counter,
    counter_signal,
    in_reach,
    is_piglin,
    pie_child_index,
    pie_spawner_share,
    piglin_group,
    piglins_within,
)

TYPES = ("bridge", "housing", "treasure", "stables")
RAMPARTS = {"bridge": 2, "housing": 2, "treasure": 2, "stables": 3}


def det(cls, *, conf=1.0, tags=(), dist=None, yaw=None, yo=None, po=None, track=None):
    return Detection(cls=cls, confidence=conf, tags=tuple(tags), distance_est=dist, world_yaw=yaw, yaw_offset_deg=yo, pitch_offset_deg=po, track_id=track)


def test_counter_signal_needs_all_three_numbers():
    assert counter_signal(F3Readout(entities_loaded=150, mob_counts={"monster": 80, "creature": 30})) == 40.0
    assert counter_signal(F3Readout(entities_loaded=150, mob_counts={"monster": 80})) is None
    assert counter_signal(F3Readout(mob_counts={"monster": 80, "creature": 30})) is None
    assert counter_signal(None) is None


@pytest.mark.parametrize(
    "samples,klass",
    [
        ([30, 31, 29], CounterClass.LOADED),
        ([12, 15, 40], CounterClass.PARTIAL),  # median 15: the partial band
        ([2, 3, None], CounterClass.NONE),
        ([None, None], CounterClass.UNKNOWN),
    ],
)
def test_classify_counter(samples, klass):
    r = classify_counter(samples, threshold=25.0, partial_floor=10.0)
    assert r.klass is klass
    if klass is CounterClass.UNKNOWN:
        assert r.signal is None
    else:
        assert r.signal is not None


def test_pie_chart_descent_and_spawner_share():
    root = PieChart(path=("root",), entries=(PieEntry(name="tick", pct_of_parent=72.0, index=1), PieEntry(name="gameRenderer", pct_of_parent=20.0, index=2)))
    assert pie_child_index(root, "tick") == 1
    assert pie_child_index(root, "level") is None
    assert pie_spawner_share(root) is None  # not on the blockEntities slice: unknown, never zero
    be = PieChart(path=("root", "tick", "level", "entities", "blockEntities"), entries=(PieEntry(name="chest", pct_of_parent=40.0, index=1), PieEntry(name="mob_spawner", pct_of_parent=60.0, index=2)))
    assert pie_spawner_share(be) == 60.0
    none = PieChart(path=("root", "tick", "level", "entities", "blockEntities"), entries=(PieEntry(name="chest", pct_of_parent=100.0, index=1),))
    assert pie_spawner_share(none) == 0.0
    assert pie_spawner_share(None) is None


def test_classify_bastion_types():
    stables = classify_bastion([det("structure.bastion", conf=0.9, tags=("rampart_count:3",))], TYPES, RAMPARTS, min_confidence=0.5)
    assert stables.bastion_type == "stables" and stables.confident
    bridge = classify_bastion([det("structure.bastion", conf=0.9, tags=("rampart_count:2", "bridge"))], TYPES, RAMPARTS, min_confidence=0.5)
    assert bridge.bastion_type == "bridge" and bridge.confident and bridge.has_bridge
    two = classify_bastion([det("structure.bastion", conf=0.9, tags=("rampart_count:2",))], TYPES, RAMPARTS, min_confidence=0.5)
    assert two.bastion_type == "unknown" and not two.confident and set(two.candidates) == {"housing", "treasure"}
    one = classify_bastion([det("structure.bastion", conf=0.9, tags=("rampart_count:1",))], TYPES, RAMPARTS, min_confidence=0.5)
    assert one.bastion_type == "unknown" and "stables" in one.candidates  # too little in view: nothing excluded
    direct = classify_bastion([det("structure.bastion", conf=0.9, tags=("type:housing",))], TYPES, RAMPARTS, min_confidence=0.5)
    assert direct.bastion_type == "housing" and direct.confident
    low = classify_bastion([det("structure.bastion", conf=0.2, tags=("rampart_count:3",))], TYPES, RAMPARTS, min_confidence=0.5)
    assert low.bastion_type == "unknown" and not low.confident
    assert classify_bastion([], TYPES, RAMPARTS, min_confidence=0.5).bastion_type == "unknown"


def test_sight_tracker_counts_unbroken_sight_per_mob():
    tr = SightTracker("entity.minecraft.blaze")
    a = det("entity.minecraft.blaze", track=1, yaw=10.0, dist=4.0)
    b = det("entity.minecraft.blaze", track=2, yaw=50.0, dist=5.0)
    tr.update(0, [a])
    tr.update(20, [a, b])
    assert tr.longest(20) == 20 and tr.count == 2
    tr.update(40, [b])  # a lost from view: its streak ends
    assert tr.longest(40) == 20
    tr.update(50, [a, b])
    assert tr.longest(50) == 30  # b since 20; a restarted at 50
    tr.update(60, [])
    assert tr.longest(60) == 0
    # untracked detections match by bearing and distance
    tr2 = SightTracker("entity.minecraft.blaze")
    tr2.update(0, [det("entity.minecraft.blaze", yaw=10.0, dist=4.0)])
    tr2.update(10, [det("entity.minecraft.blaze", yaw=14.0, dist=4.5)])
    assert tr2.longest(10) == 10
    tr2.update(20, [det("entity.minecraft.blaze", yaw=90.0, dist=4.5)])
    assert tr2.longest(20) == 0
    tr2.update(25, [det("entity.minecraft.piglin", yaw=90.0, dist=4.5)])
    assert tr2.count == 0


def test_piglin_group_and_radius():
    dets = [
        det("entity.minecraft.piglin", yaw=10.0, dist=5.0),
        det("entity.minecraft.piglin", yaw=-10.0, dist=6.0),
        det("entity.minecraft.piglin", yaw=0.0, dist=7.0, tags=("baby",)),
        det("entity.minecraft.piglin", yaw=0.0, dist=30.0),
        det("entity.minecraft.zombified_piglin", yaw=0.0, dist=4.0),
        det("entity.minecraft.piglin", yaw=5.0, dist=8.0, tags=("aggro",)),
    ]
    g = piglin_group(dets, max_distance=12.0)
    assert len(g.adults) == 3 and len(g.babies) == 1 and len(g.hostile) == 1
    assert g.bearing_yaw == pytest.approx(5.0 / 3.0, abs=0.5)
    assert g.distance == 6.0
    assert not is_piglin(dets[4])
    assert len(piglins_within(dets, 16.0)) == 4
    assert piglins_within(None, 16.0) is None  # unknown channel: unknown, never "none"
    assert len(piglins_within([det("entity.minecraft.piglin")], 16.0)) == 1  # unknown distance counts as within


def test_in_reach():
    assert in_reach(det("entity.minecraft.blaze", dist=2.5), 3.0, 0.25)
    assert not in_reach(det("entity.minecraft.blaze", dist=3.0), 3.0, 0.25)
    assert not in_reach(det("entity.minecraft.blaze"), 3.0, 0.25)
