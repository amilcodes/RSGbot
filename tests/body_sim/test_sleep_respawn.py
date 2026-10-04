"""Day cycle, beds (refusal box, daytime spawn click, explosions outside the Overworld), respawn."""

import pytest

from rsg.bodies.sim.damage import DamageKind
from rsg.bodies.sim.testkit import bed, fill, flat_world, give, place_player, run_until, set_block
from rsg.core.units import Dimension

OW, NE = Dimension.OVERWORLD, Dimension.NETHER


def _use_bed(w, foot):
    p = w.player
    from rsg.core.units import Vec3, facing_to

    f = facing_to(Vec3(*p.eye()), Vec3(foot[0] + 0.5, foot[1] + 0.4, foot[2] + 0.5))
    p.yaw, p.pitch = f.yaw, f.pitch
    w.press_use()
    w.release_use()


def _keys(w):
    return [c.key for c in w.chat_log]


def test_daytime_click_sets_spawn_with_the_message_but_no_sleep():
    w = flat_world(1, day_time=6000)
    foot = bed(w, 0, 70, 2)
    _use_bed(w, foot)
    assert w.player.spawn is not None and w.player.spawn.bed == foot and w.player.spawn.confirmed_by_message
    assert _keys(w)[-2:] == ["block.minecraft.set_spawn", "block.minecraft.bed.no_sleep"]
    assert w.player.sleeping == 0


def test_sleep_at_night_skips_to_morning_after_the_fact_seconds():
    w = flat_world(2, day_time=w_start() if False else 13000)
    foot = bed(w, 0, 70, 2)
    _use_bed(w, foot)
    assert w.player.sleeping == 1 and "block.minecraft.set_spawn" in _keys(w)
    w.run(w.rules.sleep_ticks)
    assert w.day_time < 100 and w.events("slept")


def w_start() -> int:
    return 0


def test_sleep_refused_before_the_window_and_with_monsters_in_the_refusal_box():
    w = flat_world(3, day_time=12523)
    assert w.rules.sleep_window_start == 12542  # conservative candidate
    foot = bed(w, 0, 70, 2)
    _use_bed(w, foot)
    assert w.player.sleeping == 0
    w = flat_world(4, day_time=14000)
    foot = bed(w, 0, 70, 2)
    hb, vb = w.rules.refusal_box
    z = w.spawn_mob("zombie", OW, (hb - 1 + 0.5, 70, 2.5))
    z.wander_timer = 10**9
    fill(w, int(hb) - 3, 70, -2, int(hb) - 3, 72, 6, "minecraft:stone")  # wall so it cannot reach
    _use_bed(w, foot)
    # 1.16.1 order: the respawn point is set (with its message) before the monster refusal
    assert w.player.sleeping == 0 and _keys(w)[-2:] == ["block.minecraft.set_spawn", "block.minecraft.bed.not_safe"]
    assert w.player.spawn is not None and w.player.spawn.bed == foot
    z.removed = True
    far = w.spawn_mob("zombie", OW, (hb + 6.5, 70, 2.5))
    far.wander_timer = 10**9
    _use_bed(w, foot)
    assert w.player.sleeping == 1


def test_reclicking_the_same_bed_posts_no_second_set_spawn_message():
    w = flat_world(11, day_time=6000)
    foot = bed(w, 0, 70, 2)
    _use_bed(w, foot)
    _use_bed(w, foot)
    assert _keys(w).count("block.minecraft.set_spawn") == 1
    assert len(w.events("spawn_set")) == 1
    other = bed(w, 3, 70, 2)
    place_player(w, 3.5, 70, 0.5)
    _use_bed(w, other)
    assert _keys(w).count("block.minecraft.set_spawn") == 2 and w.player.spawn.bed == other


def test_a_calm_enderman_blocks_sleep_but_a_calm_zombified_piglin_does_not():
    w = flat_world(12, day_time=14000)
    foot = bed(w, 0, 70, 2)
    e = w.spawn_mob("enderman", OW, (4.5, 70, 2.5))
    e.wander_timer = 10**9
    assert not e.aggro
    _use_bed(w, foot)
    assert w.player.sleeping == 0 and _keys(w)[-1] == "block.minecraft.bed.not_safe"
    e.removed = True
    zp = w.spawn_mob("zombified_piglin", OW, (4.5, 70, 2.5))
    zp.wander_timer = 10**9
    _use_bed(w, foot)
    assert w.player.sleeping == 1


def test_bed_explodes_outside_the_overworld():
    w = flat_world(5, dim=NE)
    foot = bed(w, 0, 70, 4, dim=NE)
    place_player(w, 0.5, 70, 1.5, dim=NE)
    _use_bed(w, foot)
    assert w.events("bed_exploded") and w.events("explosion")[-1].data["source"] == "bed"
    assert w.player.spawn is None
    assert w.block_name(NE, 0, 70, 4) != "minecraft:white_bed"


def test_respawn_at_the_bed_or_world_spawn_when_the_bed_is_gone():
    w = flat_world(6, day_time=6000)
    foot = bed(w, 10, 70, 10)
    place_player(w, 10.5, 70, 8.5)
    _use_bed(w, foot)
    place_player(w, -10.5, 70, -10.5)
    w.kill_player(DamageKind.MELEE, source="zombie")
    w.respawn()
    assert abs(w.player.x - 10.5) <= 3 and abs(w.player.z - 10.5) <= 3
    w.remove_block(OW, *foot)
    w.kill_player(DamageKind.MELEE, source="zombie")
    w.respawn()
    assert "block.minecraft.spawn.not_valid" in _keys(w) and w.player.spawn is None
    sx, sy, sz = w.world_spawn
    assert abs(w.player.x - sx) < 25 and abs(w.player.z - sz) < 25


def test_day_time_cycle_and_sky_light():
    w = flat_world(7, day_time=0)
    assert w.is_day() and w.sky_light() == 15
    w.run(13900)
    assert not w.is_day() and w.sky_light() == w.rules.daycycle["night_sky_light"]
    w.run(24000 - 13900)
    assert w.day_time == 0 and w.total_days == 1
