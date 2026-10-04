"""Wire snapshot -> CHANNEL_PAYLOAD conversion at overlay precision."""

import math

import pytest

from rsg.core.observation import (
    ChatKind,
    DeathCause,
    EyeBehaviour,
    EyeOutcome,
    HazardKind,
    ScreenType,
)
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Cardinal, Dimension, Vec3
from rsg.bodies.state import convert
from rsg.bodies.state.constants import StateBodyTuning
from rsg.bodies.state.cursor import GuiGeometry
from rsg.bodies.state.protocol import WireSnapshot
from rsg.bodies.state.testing import core_facts, wire_snapshot

FACTS = core_facts()


def snap(**kw) -> WireSnapshot:
    return WireSnapshot.model_validate(wire_snapshot(**kw))


def test_f3_precision_block_and_chunk_lines():
    s = snap(player__pos=[-123.45678, 70.123456789, 456.0005], player__yaw=math.pi - math.radians(37.25), player__pitch=-math.radians(12.35))
    f3 = convert.to_f3(s)
    assert f3.xyz == Vec3(-123.457, 70.12346, 456.001)
    assert f3.block == BlockPos(-124, 70, 456)
    assert f3.chunk_relative == (-124 & 15, 70 & 15, 456 & 15) == (4, 6, 8)
    assert f3.chunk == (-8, 4, 28)
    assert f3.facing.yaw == 37.3 and f3.facing.pitch == 12.4  # %.1f half-up
    assert f3.facing_cardinal is Cardinal.SOUTH  # floor(37.25 / 90 + 0.5) & 3 == 0
    assert f3.dimension is Dimension.OVERWORLD
    assert (f3.entities_rendered, f3.entities_loaded) == (4, 40)
    assert f3.targeted_block == BlockPos(10, 63, -22) and f3.targeted_block_id == "minecraft:stone"
    assert f3.fps is None and f3.mob_counts is None and f3.local_difficulty is None
    assert f3.bastion_signal() is None  # no spawn-cap line on a dedicated server


def test_f3_with_a_server_spawn_cap_provider_gives_the_bastion_signal():
    s = snap(f3__mob_counts={"monster": 5, "creature": 3}, f3__entities_loaded=40)
    assert convert.to_f3(s).bastion_signal() == 32


def test_f3_day_is_reported_only_with_its_local_difficulty_line():
    assert convert.to_f3(snap(f3__day=3, f3__local_difficulty=None)).day is None
    f3 = convert.to_f3(snap(f3__day=3, f3__local_difficulty=1.5))
    assert (f3.local_difficulty, f3.day) == (1.5, 3)


def test_f3_closed_or_unspawned_is_none():
    assert convert.to_f3(snap(f3={"open": False})) is None
    assert convert.to_f3(snap(player=None)) is None


def test_hud_shows_what_the_hud_shows():
    hud = convert.to_hud(snap(player__health=17.5, player__absorption=2.2), FACTS)
    assert hud.health == 18.0 and hud.absorption == 3.0  # half-heart sprites
    assert hud.saturation_estimate is None
    assert hud.hunger == 18 and hud.armor == 2 and hud.xp_level == 3 and hud.selected_slot == 1
    assert len(hud.hotbar) == 9 and hud.hotbar[0].stack.count == 32 and hud.hotbar[1].state.value == "empty"
    assert hud.offhand.stack.item == "minecraft:shield"
    assert hud.effects[0].effect == "minecraft:fire_resistance" and hud.effects[0].remaining_s is None
    assert hud.attack_cooldown == pytest.approx(1.0)  # 5 ticks at attack speed 4
    assert hud.mounted is False and hud.air == 10


@pytest.mark.parametrize(("air", "bubbles"), [(300, 10), (299, 10), (285, 10), (282, 10), (281, 10), (152, 5), (2, 0), (0, 0), (-20, 0)])
def test_air_bubbles(air, bubbles):
    assert convert.air_bubbles(air, FACTS) == bubbles


def test_effect_timers_only_on_the_inventory_screen():
    inv = snap(
        screen={"type": "inventory", "title": None, "slots": {}, "cursor": None, "recipe_book_open": False},
        player__effects=[{"id": "minecraft:fire_resistance", "amplifier": 0, "duration_ticks": 3600}],
    )
    e = convert.to_hud(inv, FACTS).effects[0]
    assert e.remaining_s == 180.0 and e.amplifier == 0
    leaky = snap(player__effects=[{"id": "minecraft:speed", "amplifier": 1, "duration_ticks": 40}])
    e2 = convert.to_hud(leaky, FACTS).effects[0]
    assert e2.remaining_s is None and e2.amplifier is None  # even if the bridge sent them


def test_attack_cooldown():
    assert convert.attack_cooldown(0, 4.0) == 0.0
    assert convert.attack_cooldown(2, 4.0) == pytest.approx(0.4)
    assert convert.attack_cooldown(None, 4.0) == 1.0
    assert convert.attack_cooldown(3, None) is None


def test_screen_slots_cursor_widgets():
    s = snap(screen={"type": "chest_small", "title": "Chest", "slots": {"0": {"item": "minecraft:ender_pearl", "count": 12}, "1": None},
                     "cursor": None, "recipe_book_open": None})
    st = convert.to_screen(s, GuiGeometry(1280, 720, 2))
    assert st.screen is ScreenType.CHEST_SMALL
    assert st.slots[0].stack.item == "minecraft:ender_pearl" and st.slots[1].state.value == "empty"
    assert st.cursor.state.value == "empty" and st.title.text == "Chest"
    dead = convert.to_screen(snap(screen={"type": "death"}), GuiGeometry(1280, 720, 2))
    assert set(dead.widgets) == {"death.respawn", "death.title_screen"}
    assert convert.to_screen(snap(screen={"type": "in_game"}), None).cursor is None


def _entity(eid, name, pos, w=0.6, h=1.95, **kw):
    return {"id": eid, "name": name, "kind": "mob", "pos": pos, "width": w, "height": h, "visible_fraction": 1.0, **kw}


def test_detections_projection_classes_tags_and_tracks():
    # player at (10.5, 64, -20.25) facing north (Mineflayer yaw 0)
    ents = [
        _entity(5, "blaze", [10.5, 64.0, -30.25]),
        _entity(6, "item", [9.5, 64.0, -25.25], 0.25, 0.25, item={"item": "minecraft:ender_pearl", "count": 2}),
        _entity(7, "eye_of_ender", [10.5, 70.0, -26.25], 0.25, 0.25),
    ]
    s = snap(entities=ents, hitboxes=True)
    tracks = convert.TrackIds(gap_ticks=10)
    dets = convert.to_detections(s, tracks)
    assert [d.cls for d in dets] == ["entity.minecraft.blaze", "item.minecraft.ender_pearl", "eye_of_ender"]
    blaze = dets[0]
    assert blaze.center_px[0] == pytest.approx(640.0)
    assert blaze.yaw_offset_deg == pytest.approx(0.0, abs=1e-9)
    assert blaze.world_yaw == pytest.approx(180.0) or blaze.world_yaw == pytest.approx(-180.0)
    assert blaze.distance_est == pytest.approx(math.hypot(10.0, 64.975 - 65.62))
    assert "hitbox_visible" in blaze.tags and blaze.confidence == 1.0
    assert dets[1].yaw_offset_deg < 0  # x = 9.5 is west, i.e. left when facing north
    first = [d.track_id for d in dets]
    again = convert.to_detections(snap(entities=ents, tick=105), tracks)
    assert [d.track_id for d in again] == first
    later = convert.to_detections(snap(entities=ents, tick=200), tracks)
    assert all(a != b for a, b in zip(first, [d.track_id for d in later]))  # long gap: new tracks


def test_hazards_cluster_lava_and_find_drops_and_void():
    blocks = [
        {"pos": [12, 63, -24], "name": "lava", "face": "up", "distance": 4.0},
        {"pos": [13, 63, -24], "name": "lava", "face": "up", "distance": 4.5},
        {"pos": [30, 63, -24], "name": "lava", "face": "up", "distance": 20.0},
        {"pos": [11, 55, -22], "name": "stone", "face": "up", "distance": 9.0},  # 8 below the feet, 1.9 away
        {"pos": [11, 61, -22], "name": "stone", "face": "up", "distance": 4.0},  # 2 below: harmless
    ]
    s = snap(blocks=blocks, void_rays=[{"dir": [0.0, -1.0, 0.0], "distance": 70.0}])
    hz = convert.to_hazards(s, FACTS, StateBodyTuning())
    lava = [h for h in hz if h.kind is HazardKind.LAVA]
    assert len(lava) == 2 and lava[0].distance_est == 4.0
    drops = [h for h in hz if h.kind is HazardKind.DROP]
    assert len(drops) == 1 and drops[0].depth_blocks == 8.0
    assert [h for h in hz if h.kind is HazardKind.VOID]


def test_first_damaging_fall_comes_from_the_fact_formula():
    # cited floor(d - 3) gives 4.0; the fact note's planning reading ceil(d - 3) gives 3.5: the hazard
    # detector takes the conservative one (slabs and half-block steps matter).
    assert convert.first_damaging_fall(FACTS) == 3.5
    assert convert.conservative_fall_damage("floor(d - 3)", 3.5) == 1
    assert convert.conservative_fall_damage("floor(d - 3)", 3.0) == 0
    assert convert.eval_fall_formula("floor(d - 3)", 5.5) == 2
    assert convert.eval_fall_formula("ceil(d - 3) * 1", 3.5) == 1
    with pytest.raises(ValueError):
        convert.eval_fall_formula("__import__('os')", 1)


def test_chat_windows_by_kind():
    chat = [
        {"text": "<x> hi", "kind": "chat", "translate": None, "args": [], "age_ticks": 40},
        {"text": "Respawn point set", "kind": "system", "translate": "block.minecraft.set_spawn", "args": [], "age_ticks": 10},
        {"text": "old bar", "kind": "actionbar", "translate": None, "args": [], "age_ticks": 100},
        {"text": "fresh bar", "kind": "actionbar", "translate": None, "args": [], "age_ticks": 20},
    ]
    lines = convert.to_chat(snap(chat=chat), FACTS)
    assert [l.text.text for l in lines] == ["Respawn point set", "fresh bar", "<x> hi"]
    assert lines[1].kind is ChatKind.ACTIONBAR and lines[0].age_s == 0.5


def test_bossbar_colour_index():
    b = convert.to_bossbar(snap(bossbars=[{"name": "Ender Dragon", "fraction": 0.75, "color": 5}]))
    assert b.name == "Ender Dragon" and b.fraction == 0.75 and b.color == "purple"
    assert convert.to_bossbar(snap()) is None


@pytest.mark.parametrize(
    ("key", "args", "cause"),
    [
        ("death.attack.lava", [], DeathCause.LAVA),
        ("death.attack.lava.player", [], DeathCause.LAVA),
        ("death.attack.outOfWorld", [], DeathCause.VOID),
        ("death.fell.accident.generic", [], DeathCause.FALL),
        ("death.attack.fall", [], DeathCause.FALL),
        ("death.attack.inFire", [], DeathCause.FIRE),
        ("death.attack.hotFloor", [], DeathCause.FIRE),
        ("death.attack.explosion.player", [], DeathCause.EXPLOSION),
        ("death.attack.badRespawnPoint.message", [], DeathCause.EXPLOSION),
        ("death.attack.drown", [], DeathCause.DROWNING),
        ("death.attack.starve", [], DeathCause.STARVATION),
        ("death.attack.inWall", [], DeathCause.SUFFOCATION),
        ("death.attack.magic", [], DeathCause.MAGIC),
        ("death.attack.dragonBreath", [], DeathCause.DRAGON),
        ("death.attack.mob", ["rsg_agent", "entity.minecraft.ender_dragon"], DeathCause.DRAGON),
        ("death.attack.mob", ["rsg_agent", "entity.minecraft.zombie"], DeathCause.MOB),
        ("death.attack.arrow.item", [], DeathCause.MOB),
        ("death.attack.cactus", [], DeathCause.UNKNOWN),
        (None, [], DeathCause.UNKNOWN),
    ],
)
def test_death_causes(key, args, cause):
    assert convert.death_cause(key, args) is cause


def test_death_info():
    alive = convert.to_death(snap())
    assert alive.dead is False and alive.cause is None
    d = convert.to_death(snap(death={"dead": True, "message": "x hit the ground too hard", "translate": "death.attack.fall", "args": ["x"]}))
    assert d.dead and d.cause is DeathCause.FALL and d.message.text == "x hit the ground too hard"


def test_pie():
    p = convert.to_pie(snap(pie={"open": True, "path": ["root", "tick", "level", "entities", "blockEntities"],
                                 "entries": [{"name": "mob_spawner", "index": 1}]}))
    assert p.path[-1] == "blockEntities" and p.find("spawner").index == 1 and p.find("spawner").pct_of_parent is None
    assert convert.to_pie(snap()) is None


def _eye_snap(tick, eye_pos=None, extra_entities=(), sounds=(), yaw=0.0):
    ents = list(extra_entities)
    if eye_pos is not None:
        ents.append(_entity(50, "eye_of_ender", eye_pos, 0.25, 0.25))
    return snap(tick=tick, seq=tick, entities=ents, sounds=list(sounds), player__yaw=yaw)


def test_eye_tracker_rising_then_dropped():
    tr = convert.EyeTracker(StateBodyTuning())
    st = Stamp(tick=0)
    assert tr.update(_eye_snap(1), st) is None
    for t, y in zip(range(2, 8), (66, 67, 68, 69, 70, 71)):
        throw = tr.update(_eye_snap(t, [10.5, y, -25.25]), st)
    assert throw.throw_id == 1 and throw.behaviour is EyeBehaviour.RISING and throw.outcome is EyeOutcome.IN_FLIGHT
    assert throw.thrown_from == Vec3(10.5, 64.0, -20.25) and len(throw.samples) == 6
    assert throw.aligned_facing is not None and throw.alignment_error_deg is not None  # straight ahead
    item = _entity(51, "item", [10.5, 70.0, -25.25], 0.25, 0.25, item={"item": "minecraft:ender_eye", "count": 1})
    done = tr.update(_eye_snap(9, None, [item]), st)
    assert done.outcome is EyeOutcome.DROPPED


def test_eye_tracker_reads_positions_and_facing_at_f3_precision():
    tr = convert.EyeTracker(StateBodyTuning())
    st = Stamp(tick=0)
    yaw = math.radians(0.123456)  # Mineflayer radians: F3 yaw 179.876544 (north), the overlay prints 179.9
    s0 = snap(tick=1, seq=1, entities=[], player__yaw=yaw, player__pos=[10.123456, 64.0000049, -20.98765])
    tr.update(s0, st)
    eye = _entity(50, "eye_of_ender", [10.1, 66.0, -25.0], 0.25, 0.25)
    throw = tr.update(s0.model_copy(update={"tick": 2, "seq": 2, "entities": [WireSnapshot.model_validate(wire_snapshot(entities=[eye])).entities[0]]}), st)
    assert throw.thrown_from == Vec3(10.123, 64.0, -20.988)
    assert throw.aligned_facing is not None
    for v in (throw.aligned_facing.yaw, throw.aligned_facing.pitch):
        assert round(v, 1) == v, "a reader triangulates from the 0.1 degree F3 facing"
    assert throw.aligned_facing.yaw == 179.9


def test_eye_tracker_sinking_then_shattered_and_a_new_throw():
    tr = convert.EyeTracker(StateBodyTuning())
    st = Stamp(tick=0)
    for t, y in zip(range(1, 6), (70, 69.5, 69, 68.5, 68)):
        throw = tr.update(_eye_snap(t, [12.5, y, -40.25]), st)
    assert throw.behaviour is EyeBehaviour.SINKING
    shatter = {"name": "entity.ender_eye.death", "sound_id": None, "category": "neutral", "pos": [12.5, 68.0, -40.25],
               "volume": 1.0, "pitch": 1.0, "age_ticks": 0}
    done = tr.update(_eye_snap(6, None, sounds=[shatter]), st)
    assert done.outcome is EyeOutcome.SHATTERED
    nxt = tr.update(_eye_snap(30, [10.5, 66, -24.25]), st)
    assert nxt.throw_id == 2 and nxt.outcome is EyeOutcome.IN_FLIGHT


def test_eye_tracker_gives_up_as_unknown_when_the_eye_just_vanishes():
    tr = convert.EyeTracker(StateBodyTuning())
    st = Stamp(tick=0)
    tr.update(_eye_snap(1, [10.5, 66, -25.25]), st)
    tr.update(_eye_snap(2, [10.5, 67, -25.25]), st)
    assert tr.update(_eye_snap(5), st).outcome is EyeOutcome.IN_FLIGHT
    assert tr.update(_eye_snap(20), st).outcome is EyeOutcome.UNKNOWN
