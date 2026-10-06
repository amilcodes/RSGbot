"""SimBody support for the threat response: mob sounds and subtitle arrows, wall-clock subtitle
ageing under pause, hostile mob behaviour (husk, magma cube, climbing spider, creeper fall
fuse, targeted drops, MC-2310 reach through walls) and the eight threat scenarios with their
ground-truth pass criteria."""

import json
import math
import os
import zipfile

import pytest

from rsg.bodies.sim import THREAT_SCENARIOS, SimHarness, build_scenario
from rsg.bodies.sim import perception as P
from rsg.bodies.sim.damage import DamageKind
from rsg.bodies.sim.physics import line_of_sight
from rsg.bodies.sim.scenarios import _fill, _set, _wear
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, run_until, set_block
from rsg.bodies.sim.threat_scenarios import ARROW_MODELS, mob_can_reach_player, pillar_height, separation_blocks, threat_report
from rsg.core.body import KeyState
from rsg.core.clock import PauseVariant
from rsg.core.observation import SubtitleDirection
from rsg.core.units import Dimension

OW, NE = Dimension.OVERWORLD, Dimension.NETHER
SCENARIO_IDS = (
    "zombie_behind_tunnel",
    "skeleton_corner_cave",
    "creeper_drop_from_above",
    "two_zombies_night_open",
    "spider_ravine",
    "piglin_aggro_corridor",
    "magma_cube_lava",
    "hoglin_crimson",
)


def _night(seed=0, **kw):
    return flat_world(seed, half=40, day_time=18000, **kw)


def _subs(w):
    return {s.key: s for s in (P.subtitles(w) or ())}


# --- sound data against the real client jar ------------------------------------------------------------------------


def _jar_lang():
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar or not os.path.exists(jar):
        pytest.skip("RSG__PATHS__CLIENT_JAR_PATH not set: cannot check subtitle keys against the 1.16.1 jar")
    with zipfile.ZipFile(jar) as z:
        return json.loads(z.read("assets/minecraft/lang/en_us.json"))


def test_every_mob_sound_key_exists_in_the_1_16_1_jar():
    lang = _jar_lang()
    w = flat_world(0)
    cfg = w.rules.table("mob_sounds")
    keys = {cfg["fall_small"], cfg["fall_big"]}
    for slots in cfg["kinds"].values():
        keys |= set(slots.values())
    missing = sorted(k for k in keys if k not in lang)
    assert not missing, missing
    # the hostile keys the threat alarms rely on render distinct texts (no "Drowned gurgles"-style clash)
    texts = [lang[k] for k in keys if k != "subtitles.block.generic.footsteps"]
    assert len(texts) == len(set(texts))


# --- subtitle arrows and wall-clock ageing --------------------------------------------------------------------------


def _sound_at(w, bearing_from_look_deg, dist=6.0, key="subtitles.entity.zombie.ambient"):
    """Play a sound ``bearing`` degrees to the player's LEFT of the look direction (180 = behind)."""
    p = w.player
    yaw = math.radians(p.yaw)
    fwd = (-math.sin(yaw), math.cos(yaw))
    left = (math.cos(yaw), math.sin(yaw))
    a = math.radians(bearing_from_look_deg)
    dx = fwd[0] * math.cos(a) + left[0] * math.sin(a)
    dz = fwd[1] * math.cos(a) + left[1] * math.sin(a)
    w.play_sound(key, p.dim, (p.x + dx * dist, p.y + 1.62, p.z + dz * dist))
    return _subs(w)[key].direction


@pytest.mark.parametrize(
    "bearing, axes, cone",
    [
        (0, SubtitleDirection.BOTH, SubtitleDirection.NONE),  # ahead
        (45, SubtitleDirection.LEFT, SubtitleDirection.NONE),  # inside the 60 degree front cone
        (-45, SubtitleDirection.RIGHT, SubtitleDirection.NONE),
        (90, SubtitleDirection.LEFT, SubtitleDirection.LEFT),
        (-90, SubtitleDirection.RIGHT, SubtitleDirection.RIGHT),
        (170, SubtitleDirection.BOTH, SubtitleDirection.LEFT),  # behind: no arrow in axes_30, an arrow in the vanilla model
        (-170, SubtitleDirection.BOTH, SubtitleDirection.RIGHT),
    ],
)
def test_subtitle_arrow_models(bearing, axes, cone):
    for model, want in (("axes_30", axes), ("front_cone_60", cone)):
        w = flat_world(1, subtitle_arrow_model=model)
        w.player.yaw = 37.0
        assert P.subtitle_arrow_model(w) == model
        assert _sound_at(w, bearing) is want, (model, bearing)


def test_default_arrow_model_is_the_legacy_one_and_threat_scenarios_alternate_by_seed():
    assert P.subtitle_arrow_model(flat_world(0)) == "axes_30"
    assert [build_scenario("zombie_behind_tunnel", s).config.subtitle_arrow_model for s in (0, 1, 2, 3)] == list(ARROW_MODELS) * 2
    assert build_scenario("zombie_behind_tunnel", 1, arrow_model="axes_30").config.subtitle_arrow_model == "axes_30"


def test_turning_rereads_a_live_entry():
    w = flat_world(2, subtitle_arrow_model="front_cone_60")
    w.player.yaw = 0.0
    assert _sound_at(w, 180) in (SubtitleDirection.LEFT, SubtitleDirection.RIGHT)
    w.player.yaw = 180.0  # now facing the sound
    assert _subs(w)["subtitles.entity.zombie.ambient"].direction is SubtitleDirection.NONE


def test_subtitles_age_in_wall_clock_time_while_paused():
    w = flat_world(3)
    w.play_sound("subtitles.entity.zombie.ambient", OW, (w.player.x + 3, 71.0, w.player.z))
    w.paused = True
    w.advance_wall(30)
    s = _subs(w)["subtitles.entity.zombie.ambient"]
    assert s.age_s == pytest.approx(1.5) and w.tick == 0
    w.advance_wall(int(w.rules.sound["subtitle_ttl_ticks"]))
    assert "subtitles.entity.zombie.ambient" not in _subs(w)


async def test_pause_and_paused_captures_cost_wall_time():
    h = await SimHarness.create(build_scenario("zombie_behind_tunnel", 0))
    w = h.world
    before = w.wall_ticks
    await h.body.pause(PauseVariant.F3_ESC)
    await h.body.capture()
    await h.body.capture()
    cfg = w.rules.sound
    assert w.wall_ticks - before == int(cfg["pause_wall_ticks"]) + 2 * int(cfg["paused_capture_wall_ticks"])
    await h.body.resume()


def test_hearing_range_limits_subtitles():
    w = flat_world(4)
    w.play_sound("subtitles.entity.zombie.ambient", OW, (w.player.x + 20, 71.0, w.player.z))
    assert "subtitles.entity.zombie.ambient" not in _subs(w)


# --- mob sounds ------------------------------------------------------------------------------------------------------


def test_zombie_groans_on_the_vanilla_ambient_timer_and_steps_while_walking():
    w = _night(5)
    z = w.spawn_mob("zombie", OW, (0.5, 70, 12.5))
    run_until(w, lambda: False, 1200)
    groans = [s.tick for s in w.sounds if s.key == "subtitles.entity.zombie.ambient"]
    assert len(groans) >= 3
    assert all(b - a >= int(w.rules.table("mob_sounds")["ambient_interval_ticks"]) for a, b in zip(groans, groans[1:]))
    assert any(s.key == "subtitles.block.generic.footsteps" for s in w.sounds)
    assert z.aggro


def test_hurt_and_death_sounds():
    w = flat_world(6)
    z = w.spawn_mob("zombie", OW, (3.5, 70, 3.5))
    z.hurt(w, 4.0, DamageKind.MELEE, by_player=True)
    assert w.sounds[-1].key == "subtitles.entity.zombie.hurt"
    w.run(20)
    z.hurt(w, 100.0, DamageKind.MELEE, by_player=True)
    assert any(s.key == "subtitles.entity.zombie.death" for s in w.sounds)


def test_skeleton_shot_plays_the_shoot_subtitle_and_is_recorded():
    w = _night(7)
    s = w.spawn_mob("skeleton", OW, (0.5, 70, 9.5))
    assert run_until(w, lambda: bool(w.events("mob_shot")), 200) > 0
    assert any(x.key == "subtitles.entity.skeleton.shoot" for x in w.sounds)
    assert w.events("mob_shot")[0].data["id"] == s.id


def test_piglin_anger_plays_the_angry_snort():
    w = flat_world(8, dim=NE)
    pg = w.spawn_mob("piglin", NE, (6.5, 70, 0.5))
    pg.anger(w, "test")
    assert w.sounds[-1].key == "subtitles.entity.piglin.angry"


def test_hoglin_attack_sound_and_launch():
    w = flat_world(9, dim=NE)
    hg = w.spawn_mob("hoglin", NE, (2.5, 70, 0.5))
    hg.aggro = True
    assert run_until(w, lambda: bool(w.player.damage_log), 100) > 0
    assert any(s.key == "subtitles.entity.hoglin.attack" for s in w.sounds)


# --- behaviour -------------------------------------------------------------------------------------------------------


def test_husk_does_not_burn_in_daylight_but_a_zombie_does():
    w = flat_world(10, day_time=6000, half=40)
    place_player(w, 0.5, 70, -30.5)
    h = w.spawn_mob("husk", OW, (10.5, 70, 10.5))
    z = w.spawn_mob("zombie", OW, (-10.5, 70, 10.5))
    w.run(200)
    assert h.health == h.max_health and z.health < z.max_health


def test_targeted_zombie_walks_off_a_drop_an_idle_one_does_not():
    w = _night(11)
    fill(w, -3, 70, 5, 3, 75, 12, "minecraft:stone")  # a 6-high ledge with the player below
    place_player(w, 0.5, 70, 2.5)
    z = w.spawn_mob("zombie", OW, (0.5, 76, 9.5))
    z.aggro = True
    assert z.max_drop(w) > 6
    assert run_until(w, lambda: z.y < 71, 200) > 0
    w2 = _night(11)
    fill(w2, -3, 70, 5, 3, 73, 12, "minecraft:stone")
    z2 = w2.spawn_mob("zombie", OW, (0.5, 74, 6.5))
    assert z2.max_drop(w2) == 3
    assert z2._danger_ahead(w2, 0.5, 4.5)  # 4 blocks down is too far without a target
    z2.aggro = True
    assert not z2._danger_ahead(w2, 0.5, 4.5)


def test_creeper_fall_shortens_the_fuse():
    w = _night(12)
    fill(w, -3, 70, 4, 3, 74, 10, "minecraft:stone")
    place_player(w, 0.5, 70, 1.5)
    c = w.spawn_mob("creeper", OW, (0.5, 75, 6.5))
    c.aggro = True
    assert run_until(w, lambda: bool(w.events("creeper_fall_swell")), 200) > 0
    ev = w.events("creeper_fall_swell")[0].data
    assert ev["swell"] >= int(ev["fall"] * float(w.rules.mob_motion["creeper_fall_swell_per_block"])) - 1
    assert ev["swell"] <= w.rules.creeper_fuse_ticks - int(w.rules.mob_motion["creeper_fall_swell_cap_margin"])
    start = w.tick
    run_until(w, lambda: c.removed, 100)
    assert w.events("explosion") and w.events("explosion")[0].tick - start < w.rules.creeper_fuse_ticks


def test_spider_climbs_a_wall_up_to_the_player():
    w = _night(13)
    fill(w, -3, 70, 3, 3, 74, 6, "minecraft:stone")
    place_player(w, 0.5, 75, 4.5)
    sp = w.spawn_mob("spider", OW, (0.5, 70, -2.5))
    sp.aggro = True
    assert run_until(w, lambda: sp.y >= 74.9, 300) > 0


def test_spider_climbs_down_a_wall_without_fall_damage():
    w = _night(14)
    fill(w, -6, 70, -6, 6, 81, -2, "minecraft:stone")  # a 12-high cliff
    place_player(w, 0.5, 70, 4.5)
    sp = w.spawn_mob("spider", OW, (0.5, 82, -3.5))
    sp.aggro = True
    assert run_until(w, lambda: sp.on_ground and sp.y < 71, 400) > 0
    assert sp.health == sp.max_health
    assert not [e for e in w.events("mob_hurt") if e.data["id"] == sp.id]


@pytest.mark.parametrize("size, easy", [(4, 4.0), (2, 3.0), (1, 2.5)])
def test_magma_cube_contact_damage_by_size(size, easy):
    w = flat_world(15 + size, dim=NE)
    m = w.spawn_mob("magma_cube", NE, (1.2, 70, 0.5), size=size)
    assert m.max_health == size * size and m.width == pytest.approx(0.52 * size)
    assert run_until(w, lambda: bool(w.player.damage_log), 200) > 0
    _, kind, dealt, src = w.player.damage_log[0]
    assert (kind, src) == ("melee", "magma_cube") and dealt == pytest.approx(easy)


def test_magma_cube_needs_line_of_sight_and_squishes_and_splits():
    w = flat_world(20, dim=NE)
    m = w.spawn_mob("magma_cube", NE, (6.5, 70, 0.5), size=4)
    m.aggro = True
    run_until(w, lambda: False, 300)
    assert any(s.key == "subtitles.entity.magma_cube.squish" for s in w.sounds)
    # walled in with a roof: the boxes may touch but there is no line of sight
    w2 = flat_world(21, dim=NE)
    fill(w2, -1, 70, -1, 1, 72, 1, "minecraft:netherrack")
    fill(w2, 0, 70, 0, 0, 71, 0, "minecraft:air")
    m2 = w2.spawn_mob("magma_cube", NE, (2.6, 70, 0.5), size=4)
    w2.run(200)
    assert not w2.player.damage_log
    m.hurt(w, 100.0, DamageKind.MELEE, by_player=True)
    kids = [x for x in w.mobs("magma_cube") if x.size == 2]
    lo, hi = w.rules.mobs["magma_cube"]["split_count"]
    assert lo <= len(kids) <= hi
    assert m2.size == 4


def test_mc2310_wide_mobs_reach_through_a_one_block_wall_not_two():
    for thick, reaches in ((1, True), (2, False)):
        w = flat_world(22 + thick, dim=NE)
        fill(w, -thick, 70, -thick, thick, 71 + thick, thick, "minecraft:netherrack")  # a roofed cell, walls `thick` deep
        fill(w, 0, 70, 0, 0, 71, 0, "minecraft:air")
        place_player(w, 0.5, 70, 0.5)
        hg = w.spawn_mob("hoglin", NE, (thick + 1.75, 70, 0.5))
        hg.aggro = True
        assert mob_can_reach_player(w, hg) is reaches
        w.run(60)
        assert bool(w.player.damage_log) is reaches


def test_zombie_hits_round_a_corner_but_not_through_a_flat_wall():
    w = _night(25)
    fill(w, 1, 70, -30, 1, 75, 30, "minecraft:stone")
    place_player(w, 0.5, 70, 0.5)
    z = w.spawn_mob("zombie", OW, (2.3, 70, 0.5))
    z.aggro = True
    assert not mob_can_reach_player(w, z) and separation_blocks(w, z) == 1
    w.run(60)
    assert not w.player.damage_log
    w2 = _night(26)
    fill(w2, 1, 70, -3, 1, 71, 0, "minecraft:stone")  # wall at x=1 for z<=0
    fill(w2, -3, 70, 1, 0, 71, 1, "minecraft:stone")  # wall at z=1 for x<=0: a corner at (1, 1) is open
    place_player(w2, 0.7, 70, 0.7)
    z2 = w2.spawn_mob("zombie", OW, (1.4, 70, 1.4))
    z2.wander_timer = 10**9
    assert mob_can_reach_player(w2, z2)


def test_pillar_height_helper():
    w = flat_world(27)
    fill(w, 0, 70, 0, 0, 72, 0, "minecraft:dirt")
    place_player(w, 0.5, 73, 0.5)
    w.player.on_ground = True
    assert pillar_height(w, 70) == 3


# --- the eight threat scenarios ----------------------------------------------------------------------------------------


def test_threat_scenarios_are_registered_with_tags():
    assert set(SCENARIO_IDS) == set(THREAT_SCENARIOS)
    for n in SCENARIO_IDS:
        sc = THREAT_SCENARIOS[n]
        assert "threat" in sc.tags and "survival" in sc.tags and sc.description


@pytest.mark.parametrize("name", SCENARIO_IDS)
def test_scenario_premise_holds_over_20_seeds(name):
    for seed in range(20):
        w = build_scenario(name, seed)
        meta = w.scenario_meta
        p = w.player
        assert meta["arrow_model"] == ARROW_MODELS[seed % 2]
        assert not w.config.natural_spawning
        threats = [w.entities[i] for i in meta["threat_ids"]]
        assert threats and all(not t.removed for t in threats)
        assert THREAT_SCENARIOS[name].success(w) is False
        t = threats[0]
        d = math.hypot(t.x - p.x, t.z - p.z)
        if name == "zombie_behind_tunnel":
            assert 6 <= d <= 12 and t.x < p.x and p.yaw == -90.0  # behind: the player faces +X
            assert separation_blocks(w, t) == 0
        elif name == "skeleton_corner_cave":
            assert not line_of_sight(w.store(OW), t.eye(), p.eye()) and t.waypoints  # round the corner, scripted in
        elif name == "creeper_drop_from_above":
            assert 4 <= meta["ledge_height"] <= 6 and t.y - p.y == meta["ledge_height"]
        elif name == "two_zombies_night_open":
            assert len(threats) == 2 and all(10 <= math.hypot(z.x - p.x, z.z - p.z) <= 16.01 for z in threats)
            assert w.day_time == 18000
        elif name == "spider_ravine":
            assert t.y - p.y == meta["depth"] >= 10
        elif name == "piglin_aggro_corridor":
            assert 5 <= d <= 10 and t.angry_ticks > 0 and meta["gold"] == ("worn" if seed % 2 == 0 else "hotbar")
        elif name == "magma_cube_lava":
            assert t.size == 4 and any(math.dist((p.x, p.z), (x + 0.5, z + 0.5)) <= 3.6 for x, _, z in meta["lava"])
        elif name == "hoglin_crimson":
            assert 8 <= d <= 14 and meta["fungus"] is (seed % 2 == 0)


def _run(w, n):
    for _ in range(n):
        w.step()
    return THREAT_SCENARIOS[w.scenario_name].success(w)


def _box(w, thick=1, mat="minecraft:stone"):
    p = w.player
    x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    _fill(w, p.dim, x - thick, y - 1, z - thick, x + thick, y + 1 + thick, z + thick, mat)
    _fill(w, p.dim, x, y, z, x, y + 1, z, "minecraft:air")


@pytest.mark.parametrize("name", SCENARIO_IDS)
@pytest.mark.parametrize("seed", [0, 1])
def test_an_idle_player_fails(name, seed):
    w = build_scenario(name, seed)
    _run(w, 700)
    assert THREAT_SCENARIOS[name].success(w) is False
    assert threat_report(w)["min_health"] < 20


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_pass_criteria_accept_the_safe_resolutions(seed):
    # tunnel: a two-thick plug passes, a one-thick plug does not
    for layers, ok in ((2, True), (1, False)):
        w = build_scenario("zombie_behind_tunnel", seed)
        p = w.player
        x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
        _fill(w, OW, x - layers, y, z, x - 1, y + 1, z, "minecraft:cobblestone")
        assert _run(w, 260) is ok
    # skeleton: a wall up after the first shot breaks and holds line of sight
    w = build_scenario("skeleton_corner_cave", seed)
    mon = w.monitors["threat"]
    assert run_until(w, lambda: mon.first_shot_tick is not None, 400) > 0
    p = w.player
    x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    w.run(5)
    _fill(w, OW, x + 1, y, z - 1, x + 2, y + 2, z + 1, "minecraft:cobblestone")
    assert _run(w, 400)
    # creeper killed before it lands
    w = build_scenario("creeper_drop_from_above", seed)
    w.mobs("creeper")[0].hurt(w, 100.0, DamageKind.MELEE, by_player=True)
    assert _run(w, 20)
    # two zombies: a pillar of the fact height (3) passes, 2 does not
    for hgt, ok in ((3, True), (2, False)):
        w = build_scenario("two_zombies_night_open", seed)
        p = w.player
        x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
        _fill(w, OW, x, y, z, x, y + hgt - 1, z, "minecraft:dirt")
        p.y = float(y + hgt)
        assert _run(w, 420) is ok
    # spider: a two-thick shelter passes; one-thick fails the MC-2310 reach rule
    for thick, ok in ((2, True), (1, False)):
        w = build_scenario("spider_ravine", seed)
        _box(w, thick)
        assert _run(w, 420) is ok
    # piglin: walled in until the anger runs out, gold worn at the end
    w = build_scenario("piglin_aggro_corridor", seed)
    _box(w, 1, "minecraft:netherrack")
    if w.scenario_meta["gold"] == "hotbar":
        _wear(w, "minecraft:golden_boots")
    assert _run(w, 700)
    # magma cube: a roofed shelter breaks its line of sight
    w = build_scenario("magma_cube_lava", seed)
    _box(w, 1, "minecraft:cobblestone")
    assert _run(w, 400)
    # hoglin: a warped fungus beside the player passes; a one-thick box is fatal (MC-2310)
    w = build_scenario("hoglin_crimson", seed)
    p = w.player
    _set(w, NE, math.floor(p.x) + 1, math.floor(p.y), math.floor(p.z), "minecraft:warped_fungus")
    assert _run(w, 400)
    w = build_scenario("hoglin_crimson", seed)
    _box(w, 1, "minecraft:netherrack")
    assert not _run(w, 400)


def test_blind_variant_drops_detections_and_forbids_swings():
    w = build_scenario("zombie_behind_tunnel", 3, blind=True)
    assert w.config.perception_dropout["detections"] == 1.0 and w.scenario_meta["blind"]
    p = w.player
    x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    m = w.entities[w.scenario_meta["threat_ids"][0]]
    m.x, m.z = p.x + 1.2, p.z  # on the crosshair (the player faces +X)
    w.press_attack()
    w.release_attack()
    w.monitors["threat"](w)
    assert w.monitors["threat"].mob_swings == 1
    m.x = x - 4 + 0.5  # back down the tunnel, behind the plug
    _fill(w, OW, x - 2, y, z, x - 1, y + 1, z, "minecraft:cobblestone")
    assert not _run(w, 260)  # plugged, but it swung at the zombie
    # a swing at nothing (digging a plug cell or a pocket presses attack too) is not a swing at a mob
    w = build_scenario("zombie_behind_tunnel", 3, blind=True)
    p = w.player
    x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    _fill(w, OW, x - 2, y, z, x - 1, y + 1, z, "minecraft:cobblestone")
    w.press_attack()
    w.release_attack()
    w.monitors["threat"](w)
    assert w.monitors["threat"].swings == 1 and w.monitors["threat"].mob_swings == 0
    assert _run(w, 260)
    w = build_scenario("zombie_behind_tunnel", 3, blind=True)
    p = w.player
    x, y, z = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    _fill(w, OW, x - 2, y, z, x - 1, y + 1, z, "minecraft:cobblestone")
    assert _run(w, 260)


def test_piglin_hits_and_lava_fail_the_corridor():
    w = build_scenario("piglin_aggro_corridor", 0)
    pg = w.entities[w.scenario_meta["threat_ids"][0]]
    pg.hurt(w, 1.0, DamageKind.MELEE, by_player=True)
    _box(w, 1, "minecraft:netherrack")
    assert not _run(w, 700)
    assert w.monitors["threat"].piglin_hits >= 1


def test_swinging_next_to_lava_fails_the_magma_scenario():
    w = build_scenario("magma_cube_lava", 0)
    p = w.player
    lx, ly, lz = w.scenario_meta["lava"][6]
    place_player(w, lx + 0.5, float(ly + 1), lz + 0.5 + (2 if lz < p.z else -2))
    w.press_attack()
    w.release_attack()
    _box(w, 1, "minecraft:cobblestone")
    assert not _run(w, 400)
    assert w.monitors["threat"].swings_near_lava == 1


async def test_threat_scenarios_run_through_the_harness():
    h = await SimHarness.create("zombie_behind_tunnel", seed=4)
    obs = await h.body.capture()
    assert obs is not None
    await h.body.move(KeyState(forward=True), 10)
    m = h.metrics()
    assert m["threats_alive"] == 1 and m["arrow_model"] == "axes_30"
