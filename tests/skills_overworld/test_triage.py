"""The decision tree's first branch: detection classes, merging sightings, ranking the starts."""

import pytest

from rsg.core.units import Vec3
from rsg.skills.overworld.triage import (
    STRUCTURELESS_ROUTE,
    STRUCTURE_START_ROUTE,
    Sighting,
    classify,
    merge,
    rank_starts,
)

ODDS = {"village_weaponsmith_plus_golem": 0.31, "shipwreck_treasure": 0.61, "buried_treasure": 0.74, "shipwreck_and_buried": 0.97}
HERE = Vec3(0, 64, 0)


def rank(sightings, **kw):
    args = dict(here=HERE, walk_bps=4.317, box_s=120.0, odds=ODDS, lighter_odds=0.73)
    args.update(kw)
    return rank_starts(sightings, **args)


def test_classify():
    assert classify("structure.village") == ("village", False)
    assert classify("structure.shipwreck") == ("shipwreck", False)
    assert classify("structure.ruined_portal") == ("ruined_portal", False)
    assert classify("hazard.lava") == ("lava_pool", False)
    assert classify("map.treasure_marker") == ("buried_treasure", False)
    assert classify("entity.minecraft.iron_golem") == ("village", True)
    assert classify("block.minecraft.obsidian") == ("ruined_portal", True)
    assert classify("entity.minecraft.zombie") is None


def test_merge_folds_nearby_sightings_and_upgrades_hints():
    a = Sighting("village", Vec3(100, 64, 0), 100, 0.5, ["entity.minecraft.iron_golem"], hint_only=True)
    b = Sighting("village", Vec3(110, 64, 5), 110, 0.9, ["structure.village"])
    c = Sighting("village", Vec3(400, 64, 0), 400, 0.9, ["structure.village"])
    m = merge([a, b, c])
    assert len(m) == 2
    near = min(m, key=lambda s: s.pos.x)
    assert not near.hint_only and near.confidence == 0.9 and near.count == 2
    assert set(near.classes) == {"entity.minecraft.iron_golem", "structure.village"}


def test_nothing_in_view_is_structureless():
    t = rank([])
    assert t.route == STRUCTURELESS_ROUTE and t.best is None


def test_shipwreck_beats_village_and_completes_with_the_treasure():
    v = Sighting("village", Vec3(60, 64, 0), 60, 0.9, ["structure.village"])
    s = Sighting("shipwreck", Vec3(0, 64, 60), 60, 0.9, ["structure.shipwreck"])
    t = rank([v, s])
    assert t.route == STRUCTURE_START_ROUTE
    assert [o.skill for o in t.ranked] == ["overworld.loot_shipwreck", "overworld.loot_village"]
    t2 = rank([v, s], treasure_known=True)
    ship = next(o for o in t2.ranked if o.kind == "shipwreck")
    assert ship.p_iron7 == 0.97
    assert any(o.skill == "overworld.buried_treasure" for o in t2.ranked)


def test_structures_beyond_the_box_are_left_out():
    far = Sighting("shipwreck", Vec3(900, 64, 0), 900, 0.9, ["structure.shipwreck"])
    t = rank([far])
    assert t.route == STRUCTURELESS_ROUTE and t.out_of_box and not t.ranked


def test_ruined_portal_gets_one_look_only_when_near_and_never_sets_the_route():
    rp = Sighting("ruined_portal", Vec3(20, 64, 0), 20, 0.9, ["structure.ruined_portal"])
    t = rank([rp])
    assert t.route == STRUCTURELESS_ROUTE
    assert t.best is not None and t.best.skill == "overworld.ruined_portal_look"
    far = rank([Sighting("ruined_portal", Vec3(100, 64, 0), 100, 0.9, ["structure.ruined_portal"])])
    assert not far.ranked


def test_hints_rank_below_confirmed_structures():
    hint = Sighting("village", Vec3(30, 64, 0), 30, 0.9, ["entity.minecraft.iron_golem"], hint_only=True)
    real = Sighting("village", Vec3(0, 64, 300), 300, 0.9, ["structure.village"])
    t = rank([hint, real])
    assert t.ranked[0].pos == (0.0, 64.0, 300.0)


@pytest.mark.parametrize("kind", ["village", "shipwreck"])
def test_ranked_option_describes_itself(kind):
    t = rank([Sighting(kind, Vec3(30, 64, 0), 30, 0.9, [f"structure.{kind}"])])
    d = t.ranked[0].describe()
    assert d["kind"] == kind and d["travel_s"] is not None and "score" in d
