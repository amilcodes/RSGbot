"""Terrain, structures, per-seed variation (research distributions) and loot calibration."""

import collections
import math
import random

import numpy as np
import pytest

from rsg.bodies.sim.registry import BlockRegistry
from rsg.bodies.sim.rules import SimRules
from rsg.bodies.sim.seedprofile import NetherPlanner, NetherRegion, SeedProfile
from rsg.bodies.sim.structures import _bastion_plan, roll_loot, ruined_portal_loot
from rsg.bodies.sim.terrain import NetherGen
from rsg.bodies.sim.world import SimConfig, SimWorld
from rsg.core.units import Dimension

OW, NE, END = Dimension.OVERWORLD, Dimension.NETHER, Dimension.END


@pytest.fixture(scope="module")
def rules() -> SimRules:
    return SimRules()


def test_chunks_are_identical_whatever_the_generation_order():
    a = SimWorld(SimConfig(seed=9), place_player=False)
    b = SimWorld(SimConfig(seed=9), place_player=False)
    coords = [(cx, cz) for cx in range(-3, 4) for cz in range(-3, 4)]
    for cx, cz in coords:
        a.store(OW).chunk(cx, cz)
    for cx, cz in reversed(coords):
        b.store(OW).chunk(cx, cz)
    for cx, cz in coords:
        assert bytes(a.store(OW).chunk(cx, cz).blocks) == bytes(b.store(OW).chunk(cx, cz).blocks)
    c = SimWorld(SimConfig(seed=10), place_player=False)
    assert any(bytes(c.store(OW).chunk(cx, cz).blocks) != bytes(a.store(OW).chunk(cx, cz).blocks) for cx, cz in coords)


def test_overworld_ores_caves_and_bedrock_follow_the_facts(rules):
    w = SimWorld(SimConfig(seed=4), place_player=False)
    st = w.store(OW)
    lo, hi = rules.value("ore.iron_y_range")
    iron = st.find_blocks({w.blocks.id("minecraft:iron_ore")}, range(-6, 6), range(-6, 6), 0, 159)
    assert len(iron) > 200 and iron[:, 1].max() <= hi and iron[:, 1].min() >= lo
    lava = st.find_blocks({w.blocks.LAVA}, range(-6, 6), range(-6, 6), 0, 159)
    cave_top = int(rules.value("caves.lava_flood_y_range")[1])
    if len(lava):
        assert lava[:, 1].max() <= cave_top
    assert all(st.get(x, 0, z) == w.blocks.id("minecraft:bedrock") for x in range(-8, 8) for z in range(-8, 8))


def test_nether_lava_sea_and_cavern(rules):
    w = SimWorld(SimConfig(seed=5), place_player=False)
    st = w.store(NE)
    sea = int(rules.num("nether.lava_sea_y"))
    ng = w.nether_gen
    seen_sea = 0
    for x in range(-200, 200, 13):
        for z in range(-200, 200, 17):
            f, c = ng.floor_at(x, z), ng.ceiling_at(x, z)
            assert c > f
            if f < sea:
                seen_sea += 1
                assert w.block_name(NE, x, sea - 1, z) == "minecraft:lava"
                assert w.block_name(NE, x, sea, z) in ("minecraft:air", "minecraft:nether_bricks", "minecraft:blackstone", "minecraft:polished_blackstone_bricks")
    assert seen_sea > 0


def test_seed_profiles_vary_and_follow_the_research_distributions(rules):
    profiles = [SeedProfile.from_seed(s, rules) for s in range(600)]
    lo, hi = rules.stronghold_band
    depths = collections.Counter()
    prefilled = []
    kinds = collections.Counter()
    for p in profiles:
        assert len(p.strongholds) == int(rules.num("stronghold.first_ring_count"))
        angs = sorted(s.angle_deg for s in p.strongholds)
        gaps = [(angs[(i + 1) % 3] - angs[i]) % 360 for i in range(3)]
        assert all(abs(g - 120) < 0.01 for g in gaps)
        for s in p.strongholds:
            assert lo <= s.distance <= hi
            depths[s.portal_depth] += 1
            prefilled.append(sum(s.prefilled))
        kinds[p.end_arrival.kind] += 1
        if p.end_arrival.kind == "gap":
            assert 20 <= p.end_arrival.gap <= 30
        for o in p.overworld:
            if o.kind == "buried_treasure":
                assert (o.x & 15, o.z & 15) == tuple(rules.value("buried_treasure.chunk_offset"))
    n = sum(depths.values())
    assert min(depths) >= 6, "the portal room never generates within five rooms"
    rd = rules.value("stronghold.portal_room_distance")
    assert depths[6] / n == pytest.approx(rd["exactly_6_pct"] / 100.0, abs=0.04)
    assert sum(v for k, v in depths.items() if k <= 10) / n >= rd["within_10_pct_min"] / 100.0 - 0.02
    assert np.mean(prefilled) == pytest.approx(12 * rules.num("end_portal.frame_prefilled_chance"), abs=0.15)
    assert set(kinds) == {"open", "gap", "overhang", "buried_shallow", "buried_deep"}
    assert all(abs(v / 600 - 0.2) < 0.06 for v in kinds.values())
    pri = rules.table("structures.overworld")
    for kind, name in (("village", "village"), ("ruined_portal", "ruined_portal"), ("surface_lava_pool", "lava_pool")):
        share = sum(any(o.kind == name for o in p.overworld) for p in profiles) / len(profiles)
        assert share == pytest.approx(float(pri[kind]["p"]), abs=0.06)


def test_nether_regions_fortress_share_inner_four_and_basalt_failures(rules):
    blocks = BlockRegistry(rules)
    fort = 0
    total = 0
    none_inner = 0
    types = collections.Counter()
    failures = 0
    bastions = 0
    seeds = 400
    for s in range(seeds):
        ng = NetherGen(s, rules, blocks)
        pl = NetherPlanner(s, rules, ng.biome_at)
        inner = [pl.region(rx, rz) for rx in (-1, 0) for rz in (-1, 0)]
        none_inner += not any(r.kind == "fortress" for r in inner)
        for r in inner:
            total += 1
            fort += r.kind == "fortress"
            if r.kind != "fortress":
                bastions += 1
                types[r.bastion_type] += 1
                failures += r.kind == "none"
                assert (r.failed_reason == "basalt_deltas") == (r.kind == "none")
            rx0, rz0 = r.rx * pl.size, r.rz * pl.size
            assert rx0 <= r.x < rx0 + pl.size and rz0 <= r.z < rz0 + pl.size
    assert fort / total == pytest.approx(rules.num("nether.fortress_probability"), abs=0.04)
    assert none_inner / seeds == pytest.approx(rules.num("nether.no_fortress_inner_four"), abs=0.05)
    assert set(types) == set(rules.value("bastion.types"))
    assert all(abs(v / bastions - 0.25) < 0.06 for v in types.values())
    assert 0.05 < failures / bastions < 0.3


def test_loot_pmfs_reproduce_the_iron_facts(rules):
    loot = rules.table("loot")
    facts = rules.value("loot.iron_7plus")
    rng = random.Random(1)
    lo, hi = (int(v) for v in rules.value("golem.iron_drop_range"))
    n = 20000

    def iron(table):
        return sum(s.count for s in roll_loot(rng, loot[table]) if s.item == "minecraft:iron_ingot")

    village = sum(iron("village_blacksmith") + rng.randint(lo, hi) >= 7 for _ in range(n)) / n
    ship = sum(iron("shipwreck_treasure") >= 7 for _ in range(n)) / n
    buried = sum(iron("buried_treasure") >= 7 for _ in range(n)) / n
    both = sum(iron("shipwreck_treasure") + iron("buried_treasure") >= 7 for _ in range(n)) / n
    assert village == pytest.approx(facts["village_weaponsmith_plus_golem"], abs=0.02)
    assert ship == pytest.approx(facts["shipwreck_treasure"], abs=0.02)
    assert buried == pytest.approx(facts["buried_treasure"], abs=0.02)
    assert both == pytest.approx(facts["shipwreck_and_buried"], abs=0.02)


def test_ruined_portal_chest_odds_come_from_the_fact(rules):
    rng = random.Random(2)
    n = 20000
    lighter = gold = 0
    for _ in range(n):
        items = {s.item for s in ruined_portal_loot(rng, rules)}
        lighter += bool(items & {"minecraft:flint_and_steel", "minecraft:fire_charge"})
        gold += bool(items & {"minecraft:golden_boots", "minecraft:golden_helmet", "minecraft:golden_chestplate", "minecraft:golden_leggings"})
    f = rules.value("loot.ruined_portal")
    assert lighter / n == pytest.approx(f["flint_and_steel_or_fire_charge"], abs=0.015)
    assert gold / n == pytest.approx(f["gold_armour_piece"], abs=0.015)


@pytest.mark.parametrize("btype", ["bridge", "housing", "treasure", "stables"])
def test_bastion_gold_by_type(btype, rules):
    golds = []
    for i in range(12):
        w = SimWorld(SimConfig(seed=i, natural_spawning=False), place_player=False)
        rec, build = _bastion_plan(w, NetherRegion(rx=50 + i, rz=50, kind="bastion", x=50 * 432 + 100, z=50 * 432 + 100, bastion_type=btype))
        bp = build()
        golds.append(sum(1 for (b, m) in bp.cells.values() if b == w.blocks.id("minecraft:gold_block")))
        assert sum(1 for k, _, _ in bp.entities if k == "piglin") >= 6
    g = rules.bastion_gold
    if btype == "bridge":
        assert set(golds) == {int(g["bridge_chalice"])}
    elif btype == "housing":
        assert min(golds) >= g["housing"][0] and max(golds) <= g["housing"][1]
    elif btype == "treasure":
        assert np.mean(golds) == pytest.approx(float(g["treasure_ramparts_avg"]) + 9, abs=3.5)  # ramparts + the 9-block treasure-room pile
    else:
        assert max(golds) <= 4


def test_stronghold_layouts_are_trees_with_the_portal_room_at_the_planned_depth(rules):
    for seed in range(8):
        w = SimWorld(SimConfig(seed=seed), place_player=False)
        for plan in w.profile.strongholds:
            layout = w.structures.stronghold_layouts[plan.index]
            cells = [r.cell for r in layout.rooms]
            assert len(cells) == len(set(cells))
            path = layout.path_to_portal()
            assert path[0] == 0 and len(path) - 1 == plan.portal_depth
            assert layout.rooms[1].kind == "five_way"
            x0, y0, z0, x1, y1, z1 = layout.room_box(layout.rooms[0])
            for key in ("staircase", "dig_at"):
                ox, oz = rules.stronghold_offsets[key]
                wx, wz = plan.chunk[0] * 16 + ox, plan.chunk[1] * 16 + oz
                assert x0 < wx < x1 and z0 < wz < z1
            for r in layout.rooms[1:]:
                pc = layout.rooms[r.parent].cell
                assert abs(pc[0] - r.cell[0]) + abs(pc[1] - r.cell[1]) == 1


def test_end_arrival_situations_shape_the_platform_area():
    from rsg.bodies.sim.seedprofile import EndArrival

    rules = SimRules()
    for kind, check in (("gap", "void"), ("buried_deep", "buried"), ("open", "open")):
        prof = SeedProfile.from_seed(3, rules).model_copy(update={"end_arrival": EndArrival(kind=kind, gap=25, depth=6)})
        w = SimWorld(SimConfig(seed=3, natural_spawning=False), rules=rules, profile=prof)
        w.enter_end()
        st = w.store(END)
        px, py, pz = (int(v) for v in rules.end_platform[0])
        if check == "void":
            assert all(st.get(x, y, pz) == 0 for x in range(px - 25, px - 3) for y in range(0, 70))
        elif check == "buried":
            assert st.get(px, py + 3, pz) != 0 and st.get(px, py, pz) == 0
        else:
            assert st.get(px - 4, py - 1, pz) != 0 and st.get(px - 4, py, pz) == 0
