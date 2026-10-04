"""Fluid mixing (fact fluid.mixing), flow ranges, buckets, evaporation in the Nether."""

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, set_block
from rsg.core.units import Dimension

OW = Dimension.OVERWORLD


def name(w, x, y, z, dim=OW):
    return w.block_name(dim, x, y, z)


def test_lava_source_touched_by_water_on_side_or_top_becomes_obsidian():
    w = flat_world(1)
    set_block(w, 0, 70, 0, "minecraft:water")
    set_block(w, 1, 70, 0, "minecraft:lava")
    assert name(w, 1, 70, 0) == "minecraft:obsidian"
    set_block(w, 5, 71, 5, "minecraft:water")
    set_block(w, 5, 70, 5, "minecraft:lava")
    assert name(w, 5, 70, 5) == "minecraft:obsidian"


def test_water_only_underneath_does_not_make_obsidian_and_lava_falling_makes_stone():
    w = flat_world(2)
    set_block(w, 0, 70, 0, "minecraft:water")
    set_block(w, 0, 71, 0, "minecraft:lava")
    assert name(w, 0, 71, 0) == "minecraft:lava"
    w.run(40)
    assert name(w, 0, 70, 0) == "minecraft:stone"


def test_flowing_lava_touching_water_becomes_cobblestone():
    w = flat_world(3)
    place_player(w, 15.5, 70, 15.5)
    set_block(w, 0, 70, 0, "minecraft:lava")
    w.run(70)  # flowing lava reaches x = 2
    assert name(w, 2, 70, 0) == "minecraft:lava" and w.store(OW).get_meta(2, 70, 0) == 2
    set_block(w, 3, 70, 0, "minecraft:water")
    assert name(w, 2, 70, 0) == "minecraft:cobblestone"
    assert name(w, 0, 70, 0) == "minecraft:lava"


def test_lava_reach_is_three_in_the_overworld_and_seven_in_the_nether():
    w = flat_world(4)
    place_player(w, 15.5, 70, 15.5)
    set_block(w, 0, 70, 0, "minecraft:lava")
    w.run(400)
    cells = sum(1 for x in range(-10, 11) for z in range(-10, 11) if name(w, x, 70, z) == "minecraft:lava")
    assert cells == 1 + 2 * 3 * 4
    n = flat_world(4, dim=Dimension.NETHER)
    place_player(n, 15.5, 70, 15.5)
    set_block(n, 0, 70, 0, "minecraft:lava")
    n.run(400)
    cells = sum(1 for x in range(-10, 11) for z in range(-10, 11) if name(n, x, 70, z, Dimension.NETHER) == "minecraft:lava")
    assert cells == 1 + 2 * 7 * 8


def test_removing_the_source_dries_the_flow():
    w = flat_world(5)
    set_block(w, 0, 70, 0, "minecraft:water")
    w.run(60)
    set_block(w, 0, 70, 0, "minecraft:stone")
    w.run(100)
    assert not any(name(w, x, 70, z) == "minecraft:water" for x in range(-9, 10) for z in range(-9, 10))


def test_bucket_fill_and_empty_and_nether_evaporation():
    w = flat_world(6)
    give(w, ("minecraft:bucket", 1))
    set_block(w, 0, 69, 2, "minecraft:water")
    place_player(w, 0.5, 70, 0.5, yaw=0.0, pitch=45.0)
    w.press_use()
    w.release_use()
    assert w.player.inventory.held.item == "minecraft:water_bucket"
    assert name(w, 0, 69, 2) == "minecraft:air"
    w.player.pitch = 60.0
    w.press_use()
    w.release_use()
    assert w.player.inventory.held.item == "minecraft:bucket"
    assert sum(1 for x in range(-1, 2) for z in range(0, 3) if name(w, x, 70, z) == "minecraft:water") >= 1
    n = flat_world(7, dim=Dimension.NETHER)
    give(n, ("minecraft:water_bucket", 1))
    n.player.pitch = 60.0
    n.press_use()
    n.release_use()
    assert n.player.inventory.held.item == "minecraft:bucket" and n.events("water_evaporated")


def test_bucket_of_lava_next_to_water_makes_obsidian():
    w = flat_world(8)
    give(w, ("minecraft:lava_bucket", 1))
    set_block(w, 1, 70, 0, "minecraft:water")
    place_player(w, 0.5, 70, -1.5, yaw=0.0, pitch=35.0)
    hit = w.target_block()
    assert (hit.x, hit.y, hit.z, hit.face) == (0, 69, 0, (0, 1, 0))
    w.press_use()
    w.release_use()
    assert name(w, 0, 70, 0) == "minecraft:obsidian"
    assert w.player.inventory.held.item == "minecraft:bucket"


def test_lava_poured_into_a_falling_water_curtain_becomes_obsidian():
    """The playbook casting mechanism: water first (a falling curtain), then lava into its cells."""
    w = flat_world(9)
    place_player(w, 0.5, 70, -3.5, yaw=0.0, pitch=0.0)
    fill(w, 0, 74, 0, 0, 74, 0, "minecraft:water")  # source four blocks up: falls down the column
    w.run(40)
    st = w.store(OW)
    assert all(name(w, 0, y, 0) == "minecraft:water" and st.get_meta(0, y, 0) != 0 for y in (70, 71, 72, 73))
    give(w, ("minecraft:lava_bucket", 1))
    p = w.player
    from rsg.core.units import Vec3, facing_to

    set_block(w, 1, 71, 0, "minecraft:stone")  # click its west face: the target cell is the curtain cell
    p.x, p.y, p.z = 0.5, 70.0, -2.5
    f = facing_to(Vec3(*p.eye()), Vec3(0.99, 71.5, 0.5))
    p.yaw, p.pitch = f.yaw, f.pitch
    hit = w.target_block()
    assert (hit.x, hit.y, hit.z, hit.face) == (1, 71, 0, (-1, 0, 0))
    w.press_use()
    w.release_use()
    assert name(w, 0, 71, 0) == "minecraft:obsidian"


def test_water_poured_onto_a_lava_source_replaces_it_and_only_neighbours_solidify():
    """1.16.1 BucketItem.emptyBucket: the lava cell is replaced by a water source (no
    one-click obsidian); the adjacent lava source becomes obsidian by the mixing rule, and
    the poured cell must be scooped back."""
    w = flat_world(10)
    set_block(w, 0, 69, 2, "minecraft:lava")
    set_block(w, 1, 69, 2, "minecraft:lava")
    give(w, ("minecraft:water_bucket", 1))
    p = w.player
    from rsg.core.units import Vec3, facing_to

    place_player(w, 0.5, 70, 1.5)
    f = facing_to(Vec3(*p.eye()), Vec3(0.5, 69.0, 2.6))
    p.yaw, p.pitch = f.yaw, f.pitch
    hit = w.target_block()
    assert (hit.x, hit.y, hit.z, hit.face) == (0, 68, 2, (0, 1, 0))
    w.press_use()
    w.release_use()
    assert name(w, 0, 69, 2) == "minecraft:water" and w.store(OW).get_meta(0, 69, 2) == 0
    assert name(w, 1, 69, 2) == "minecraft:obsidian"
    assert w.player.inventory.held.item == "minecraft:bucket"
    w.press_use()  # scoop the water back
    w.release_use()
    assert name(w, 0, 69, 2) == "minecraft:air" and w.player.inventory.held.item == "minecraft:water_bucket"
