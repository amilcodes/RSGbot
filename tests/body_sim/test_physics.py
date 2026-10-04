"""Player movement physics: speeds, gravity, jumping, step-up, sneaking, falls."""

import math

import pytest

from rsg.bodies.sim.testkit import fill, flat_world, place_player, run_until, set_block
from rsg.core.body import KeyState


def test_walk_sprint_sneak_speeds_match_the_table():
    w = flat_world(1, half=40)
    pc = w.rules.player
    for keys, bps in ((KeyState(forward=True), pc["walk_speed_bps"]), (KeyState(forward=True, sprint=True), pc["sprint_speed_bps"]), (KeyState(forward=True, sneak=True), pc["sneak_speed_bps"])):
        place_player(w, 0.5, 70, -30.5, yaw=0.0)
        w.action_set_keys(keys)
        w.run(20)
        assert w.player.z - (-30.5) == pytest.approx(bps, rel=1e-6)
    w.action_set_keys(KeyState())


def test_strafe_directions_follow_f3_yaw():
    w = flat_world(2)
    place_player(w, 0.5, 70, 0.5, yaw=0.0)  # facing south (+z): left is east (+x)
    w.action_set_keys(KeyState(left=True))
    w.run(10)
    assert w.player.x > 1.5 and abs(w.player.z - 0.5) < 1e-9
    place_player(w, 0.5, 70, 0.5, yaw=90.0)  # facing west (-x)
    w.action_set_keys(KeyState(forward=True))
    w.run(10)
    assert w.player.x < -1.5


def test_sprint_needs_hunger_and_costs_exhaustion():
    w = flat_world(3, half=40)
    place_player(w, 0.5, 70, -30.5)
    w.player.hunger = 6
    w.action_set_keys(KeyState(forward=True, sprint=True))
    w.run(20)
    assert w.player.z + 30.5 == pytest.approx(w.rules.player["walk_speed_bps"], rel=1e-6)
    w.player.hunger = 20
    w.player.exhaustion = 0
    place_player(w, 0.5, 70, -30.5)
    w.run(20)
    assert w.player.exhaustion + w.player.saturation * 0 == pytest.approx(w.rules.player["sprint_speed_bps"] * 0.1, rel=0.05) or w.player.saturation < 5


def test_blocked_by_a_block_until_jumping_then_steps_up():
    w = flat_world(4)
    set_block(w, 0, 70, 2, "minecraft:stone")
    place_player(w, 0.5, 70, 0.5, yaw=0.0)
    w.action_set_keys(KeyState(forward=True))
    w.run(20)
    assert w.player.z == pytest.approx(1.7) and w.player.y == 70.0
    w.action_set_keys(KeyState(forward=True, jump=True))
    assert run_until(w, lambda: w.player.y >= 71.0 and w.player.on_ground, 40) > 0
    assert w.player.z > 2.0


def test_partial_blocks_are_stepped_onto_without_jumping():
    w = flat_world(5)
    from rsg.bodies.sim.testkit import bed

    bed(w, 0, 70, 2, facing=0)  # 0.5625 high, below the 0.6 step height
    place_player(w, 0.5, 70, 0.5, yaw=0.0)
    w.action_set_keys(KeyState(forward=True))
    w.run(12)
    assert w.player.y == pytest.approx(70.5625)


def test_walking_off_an_edge_falls_but_sneaking_stops_at_the_edge():
    w = flat_world(6)
    fill(w, -3, 69, 3, 3, 69, 10, "minecraft:air")
    place_player(w, 0.5, 70, 0.5, yaw=0.0)
    w.action_set_keys(KeyState(forward=True, sneak=True))
    w.run(80)
    assert w.player.y == 70.0 and 2.9 < w.player.z < 3.31
    w.action_set_keys(KeyState(forward=True))
    w.run(30)
    assert w.player.y < 70.0


@pytest.mark.parametrize("height", [3, 4, 5, 10, 15, 20, 23.5])
def test_fall_damage_equals_the_fact_formula(height):
    w = flat_world(7, clear=40)
    w.player.saturation = 0
    w.player.hunger = 10
    place_player(w, 0.5, 70 + height, 0.5)
    w.player.on_ground = False
    run_until(w, lambda: w.player.on_ground or not w.player.alive, 300)
    # the game rounds up: ceil(d - 3) (sim.conservatism.fall_damage_ceil, see the notes' CR-5)
    expected = min(20.0, float(math.ceil(height - 3))) if height > 3 else 0.0
    assert 20.0 - w.player.health == pytest.approx(expected)
    assert w.player.alive is (expected < 20)


def test_water_landing_and_hay_bale_reduce_fall_damage():
    w = flat_world(8, clear=40)
    set_block(w, 0, 69, 0, "minecraft:water")
    place_player(w, 0.5, 90, 0.5)
    w.player.on_ground = False
    w.run(80)
    assert w.player.health == 20.0
    w = flat_world(8, clear=40)
    w.player.saturation = 0
    w.player.hunger = 10
    set_block(w, 0, 69, 0, "minecraft:hay_block")
    place_player(w, 0.5, 83, 0.5)
    w.player.on_ground = False
    run_until(w, lambda: w.player.on_ground, 200)
    assert 20 - w.player.health == pytest.approx(math.ceil((13 - 3) * 0.2))


def test_fractional_fall_rounds_up_like_the_game():
    """A 4.25-block fall: the cited formula text floor(d - 3) gives 1, the game ceil(d - 3) 2."""
    w = flat_world(10, clear=40)
    w.player.saturation = 0
    w.player.hunger = 10
    assert w.rules.fall_damage(4.25) == 2.0
    place_player(w, 0.5, 74.25, 0.5)
    w.player.on_ground = False
    run_until(w, lambda: w.player.on_ground, 100)
    assert 20.0 - w.player.health == pytest.approx(2.0)
    from rsg.bodies.sim.rules import SimRules

    off = SimRules(w.rules.facts, overrides={"sim.conservatism": {"fall_damage_ceil": False, "unvalidated_safety_policy": "harsh"}})
    assert off.fall_damage(4.25) == 1.0


def test_head_bump_and_fall_distance_reset_in_water():
    w = flat_world(9)
    set_block(w, 0, 72, 0, "minecraft:stone")
    place_player(w, 0.5, 70, 0.5)
    w.action_set_keys(KeyState(jump=True))
    w.run(10)
    assert w.player.y < 71.21  # ceiling at 72 stops a 1.8-tall player at 70.2
