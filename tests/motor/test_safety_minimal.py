"""MotorConfig.safety: "standard" (every refusal stops) vs "minimal" (the advisory-pure arm: soft refusals go ahead as
warnings carried in the outcome detail and a ``motor.safety_warning`` event; the hard stops still stop).

Live blocker 2026-10-09 (FULL_to_nether 20261009-005111, direct2 advisory-pure): mine_down / staircase / tunnel
stopped after every broken block with ``motor.hazards_unreadable`` ("broke ... but the hazard channel is unknown").
The pixel hazard reading verifies 2-5 % of the frame (the F3 exclusion rects cover the left half and most of the right
half), so the opened cell is almost never in the verified view.
"""

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.commander.config import CommanderConfig, motor_safety
from rsg.motor import MotorConfig
from rsg.motor.context import HARD_STOPS
from rsg.motor.events import MotorSafetyWarning

PICK = "minecraft:stone_pickaxe"
MINIMAL = MotorConfig(safety="minimal")


def test_the_switch_is_derived_from_the_commander_config():
    assert MotorConfig().safety == "standard"
    assert motor_safety(CommanderConfig()) == "standard"
    assert motor_safety(CommanderConfig(control="advisory")) == "standard"  # advisory with its interlocks
    assert motor_safety(CommanderConfig(control="advisory", advisory={"interlocks": False})) == "minimal"  # advisory-pure
    assert motor_safety(CommanderConfig(advisory={"interlocks": False})) == "standard"  # guarded is never minimal


async def test_minimal_unknown_hazards_after_a_break_are_a_warning_and_the_staircase_goes_on(rig):
    # the twin of tests/motor/test_safety_rules.py::test_unknown_hazards_after_a_break_stop_a_staircase (standard)
    w = flat_world(seed=2, perception_dropout={"hazards": 1.0})
    give(w, (PICK, 1))
    fill(w, -6, 60, -6, 6, 69, 6, "minecraft:stone")
    r = await rig(w, config=MINIMAL)
    res = await r.m.move.staircase_down(64, "south", tool=PICK)
    assert res.ok, res
    assert r.player.y < 66.0
    warns = r.mc.safety_warnings
    assert warns and all(x.startswith("motor.hazards_unreadable") for x in warns)
    assert "safety warnings" in r.mc.warnings_text()
    ev = [e for e in r.h.sink.events if isinstance(e, MotorSafetyWarning)]
    assert ev and ev[0].reason == "motor.hazards_unreadable"


async def test_standard_still_stops_on_unknown_hazards_after_a_break(rig):
    w = flat_world(seed=2, perception_dropout={"hazards": 1.0})
    give(w, (PICK, 1))
    fill(w, -6, 60, -6, 6, 69, 6, "minecraft:stone")
    r = await rig(w)
    res = await r.m.move.staircase_down(64, "south", tool=PICK)
    assert not res.ok and res.reason == "motor.hazards_unreadable", res
    assert r.mc.safety_warnings == []


async def test_minimal_still_stops_on_lava_a_break_exposes(rig):
    w = flat_world(seed=8)
    fill(w, -6, 45, -6, 6, 69, 14, "minecraft:stone")
    set_block(w, 0, 66, 4, "minecraft:lava")
    give(w, (PICK, 1))
    r = await rig(w, config=MINIMAL)
    res = await r.m.move.staircase_down(55, "south", tool=PICK)
    assert not res.ok and res.reason in ("motor.lava_exposed", "motor.lava_ahead")
    assert r.player.health == 20 and r.player.fire_ticks == 0


def test_hard_stops_are_never_soft():
    for reason in ("motor.lava_ahead", "motor.void_ahead", "motor.lava_exposed", "motor.refused_pumpkin", "motor.refused_bed_dimension", "motor.refused_pearl_in_end"):
        assert reason in HARD_STOPS
    assert "motor.refused_lava_bucket" not in HARD_STOPS  # a hand bucket cast is the model's call in minimal (2026-10-09)


# --- the other soft refusals: refused in standard (their own tests elsewhere), warnings in minimal ----------------------

from rsg.bodies.sim.inventory import SimStack  # noqa: E402
from rsg.bodies.sim.testkit import chest, place_player  # noqa: E402
from rsg.core.observation import Detection, ScreenType  # noqa: E402
from rsg.core.units import BlockPos, Dimension, Facing  # noqa: E402
from rsg.motor import BlockFace, Face  # noqa: E402

NETHER = dict(dim=Dimension.NETHER, floor="minecraft:netherrack")


def _name(w, x, y, z):
    return w.block_name(w.player.dim, x, y, z)


def _warned(r, reason):
    return any(x.startswith(reason) for x in r.mc.safety_warnings)


async def test_dig_gates_underfoot_and_overhead(rig):
    for cfg, ok in ((None, False), (MINIMAL, True)):
        w = flat_world(seed=1)
        set_block(w, 0, 72, 0, "minecraft:stone")
        r = await rig(w, config=cfg)
        res = await r.m.blocks.break_target(BlockPos(0, 72, 0))
        assert res.ok is ok, res
        if ok:
            assert _warned(r, "motor.refused_overhead") and _name(w, 0, 72, 0) == "minecraft:air"
        else:
            assert res.reason == "motor.refused_overhead" and _name(w, 0, 72, 0) == "minecraft:stone"


async def test_guarded_blocks_and_chests_in_the_nether(rig):
    for cfg, ok in ((None, False), (MINIMAL, True)):
        w = flat_world(seed=1, **NETHER)
        give(w, (PICK, 1))
        set_block(w, 0, 70, 2, "minecraft:gold_block")
        chest(w, 1, 70, 2, [SimStack("minecraft:gold_ingot", 3)])
        r = await rig(w, config=cfg)
        res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool=PICK)
        assert res.ok is ok, res
        res = await r.m.gui.open_block(BlockPos(1, 70, 2), (ScreenType.CHEST_SMALL,))
        assert (res.reason != "motor.refused_guarded_block") is ok, res
        assert _warned(r, "motor.refused_guarded_block") is ok


async def test_flammable_near_lava_and_sword(rig):
    for cfg, ok in ((None, False), (MINIMAL, True)):
        w = flat_world(seed=1, **NETHER)
        give(w, ("minecraft:oak_planks", 4), ("minecraft:diamond_sword", 1))
        set_block(w, 1, 69, 4, "minecraft:lava")
        r = await rig(w, config=cfg)
        await r.m.aim.look_to(Facing(0.0, 40.0))  # lava in view
        res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
        assert res.ok is ok, res
        assert (_name(w, 0, 70, 2) == "minecraft:oak_planks") is ok
        res = await r.m.items.select("minecraft:diamond_sword")
        assert (res.reason != "motor.refused_sword") is ok, res
        assert _warned(r, "motor.refused_sword") is ok


async def test_an_enderman_under_the_crosshair(rig):
    det = Detection(cls="entity.minecraft.enderman", yaw_offset_deg=10.0, pitch_offset_deg=-5.0, confidence=1.0, track_id=7)
    r = await rig(flat_world(seed=2))
    res = await r.m.aim.aim_at_detection(det)
    assert not res.ok and res.reason == "motor.refused_enderman_look"
    r = await rig(flat_world(seed=2), config=MINIMAL)
    res = await r.m.aim.aim_at_detection(det)
    assert res.reason != "motor.refused_enderman_look" and _warned(r, "motor.refused_enderman_look")


async def test_a_six_block_drop_is_refused_in_standard_and_walked_in_minimal(rig):
    def plateau():
        w = flat_world(seed=21, half=30, walk_inertia=True)
        fill(w, -3, 70, -3, 3, 75, 3, "minecraft:stone")
        place_player(w, 0.5, 76.0, 0.5, yaw=0.0, pitch=30.0)
        w.player.health = 20.0
        return w

    w = plateau()
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 7.5), 0.6)
    assert not res.ok and res.reason in ("motor.drop_ahead", "motor.blocked"), res
    assert w.player.y == 76.0
    w = plateau()
    r = await rig(w, config=MINIMAL)
    res = await r.m.move.walk_to((0.5, 7.5), 0.6)
    assert w.player.y < 76.0, res  # walked off: the model chose the target
    assert _warned(r, "motor.drop_ahead") or _warned(r, "gate.edge.sneak_near_edge"), r.mc.safety_warnings


async def test_unknown_hazards_walk_upright_and_bridge_in_minimal(rig):
    w = flat_world(seed=3, perception_dropout={"hazards": 1.0})
    give(w, ("minecraft:cobblestone", 16))
    r = await rig(w, config=MINIMAL)
    seen = []
    original_set = r.mc.set_keys

    async def record_set(keys):
        if keys.forward:
            seen.append(keys.sneak)
        return await original_set(keys)

    r.mc.set_keys = record_set
    res = await r.m.move.walk_to((0.5, 4.5))
    assert res.ok, res
    assert seen and not any(seen)  # no forced crouch
    assert _warned(r, "gate.edge.sneak_near_edge")
    res = await r.m.move.sneak_bridge("south", 3, "minecraft:cobblestone")
    assert res.reason != "motor.hazards_unreadable", res


async def test_hard_stops_hold_in_minimal(rig):
    w = flat_world(seed=10)
    give(w, ("minecraft:lava_bucket", 1), ("minecraft:ender_pearl", 2))
    r = await rig(w, config=MINIMAL)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:lava_bucket")
    assert res.reason != "motor.refused_lava_bucket", res  # soft since 2026-10-09: warned, the pour goes ahead
    assert _warned(r, "motor.refused_lava_bucket"), r.mc.safety_warnings
    w = flat_world(seed=7, **NETHER)
    give(w, ("minecraft:red_bed", 1))
    r = await rig(w, config=MINIMAL)
    await r.m.items.select("minecraft:red_bed")
    await r.m.aim.look_to(Facing(0.0, 60.0))
    res = await r.m.items.use(1)
    assert not res.ok and res.reason == "motor.refused_bed_dimension"
    w = flat_world(seed=4, dim=Dimension.END, floor="minecraft:end_stone")
    give(w, ("minecraft:ender_pearl", 3))
    r = await rig(w, config=MINIMAL)
    res = await r.m.items.throw("minecraft:ender_pearl")
    assert not res.ok and res.reason == "motor.refused_pearl_in_end", res
    assert w.player.inventory.count("minecraft:ender_pearl") == 3


async def test_water_ahead_is_refused_in_standard_and_walked_into_in_minimal(rig):
    """Water is not lethal: in minimal the walk goes on with a warning (live FULL 2026-10-09 attempt 014042: four
    walks toward gravel stopped at a river). Same pond as tests/motor/test_gait_holes.py."""
    from rsg.motor.hazards import memory
    from tests.motor.test_gait_holes import FLOOR_Y, view_limited

    async def pond(config=None):
        w = flat_world(seed=13, half=30, walk_inertia=True)
        fill(w, -6, FLOOR_Y, 6, 6, FLOOR_Y, 12, "minecraft:water")
        w.player.yaw = 0.0
        r = await (rig(w) if config is None else rig(w, config=config))
        view_limited(r)
        mem = memory(r.mc)
        s = await r.mc.snap()
        now = float(s.stamp.tick) if s.stamp.tick is not None else float(s.stamp.wall) * 20.0
        for x in range(-6, 7):
            for z in range(6, 13):
                mem.water[(x, z)] = (FLOOR_Y, now)
        return w, r

    w, r = await pond()
    res = await r.m.move.walk_to((0.5, 10.5), 0.5)
    assert not res.ok and res.reason == "motor.water_ahead", res
    w, r = await pond(MINIMAL)
    res = await r.m.move.walk_to((0.5, 10.5), 0.5)
    assert res.reason != "motor.water_ahead", res
    assert w.player.z > 6.0, res  # into the pond: the model chose the target
    assert _warned(r, "motor.water_ahead"), r.mc.safety_warnings


async def test_the_lava_bucket_rule_stops_in_standard(rig):
    w = flat_world(seed=10)
    give(w, ("minecraft:lava_bucket", 1))
    r = await rig(w)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:lava_bucket")
    assert not res.ok and res.reason == "motor.refused_lava_bucket"


async def _low_light(r) -> None:
    """Every capture's F3 block light forced to 2 (no light source read near: the old look-through gate)."""
    from rsg.core.observation import ObsChannel

    body = r.mc.body
    inner = body.capture

    async def capture():
        obs = await inner()
        f3 = obs.get(ObsChannel.F3)
        if not f3.known:
            return obs
        readings = dict(obs.readings)
        readings[ObsChannel.F3] = f3.model_copy(update={"value": f3.value.model_copy(update={"light_block": 2})})
        return obs.model_copy(update={"readings": readings})

    body.capture = capture


async def test_minimal_stairs_up_in_the_nether_seal_lava_resting_on_a_block_they_break(rig):
    """Live 2026-11-07 i2: stairs dy=8 north in the Nether broke netherrack with the hazard channel unknown ("exposed lava
    cannot be ruled out": a warning under minimal safety) and lava poured in: the kit burned, 17 -> 0. Where lava hides
    (the Nether, deep underground) a blind break now looks through the opening (the cell behind it and the one above)
    whatever the block light, seals it and stops."""
    from rsg.bodies.sim.testkit import place_player
    from rsg.core.units import Dimension

    w = flat_world(seed=31, dim=Dimension.NETHER, floor="minecraft:netherrack", perception_dropout={"hazards": 1.0})
    fill(w, -3, 70, -12, 3, 80, -1, "minecraft:netherrack")
    set_block(w, 0, 75, -2, "minecraft:lava")  # on top of the second step's head cell (0, 74, -2)
    give(w, ("minecraft:iron_pickaxe", 1), ("minecraft:netherrack", 32))
    place_player(w, 0.5, 70.0, 0.5, yaw=180.0, pitch=0.0)
    r = await rig(w, config=MINIMAL)
    await _low_light(r)
    res = await r.m.move.staircase_up(74, "north", tool="minecraft:iron_pickaxe")
    assert not res.ok and res.reason == "motor.lava_exposed", res
    assert w.block_name(w.player.dim, 0, 74, -2) not in ("minecraft:air", "minecraft:lava"), w.block_name(w.player.dim, 0, 74, -2)
    assert r.player.health == 20 and r.player.fire_ticks == 0


def test_a_blind_break_looks_through_where_lava_hides_only():
    """The look through an opening whatever the light: the Nether or an unknown dimension, the Overworld below y 32;
    never the End (no lava) and not the Overworld's surface."""
    from types import SimpleNamespace

    from rsg.core.units import Dimension, Vec3
    from rsg.motor.primitives.blocks import _blind_where_lava_hides

    def snap(dim, known=False):
        return SimpleNamespace(dimension=dim, hazards_known=known)

    assert _blind_where_lava_hides(snap(Dimension.NETHER), Vec3(0, 64, 0))
    assert _blind_where_lava_hides(snap(None), Vec3(0, 64, 0))
    assert _blind_where_lava_hides(snap(Dimension.OVERWORLD), Vec3(0, 20, 0))
    assert not _blind_where_lava_hides(snap(Dimension.OVERWORLD), Vec3(0, 64, 0))
    assert not _blind_where_lava_hides(snap(Dimension.END), Vec3(0, 20, 0))
    assert not _blind_where_lava_hides(snap(Dimension.NETHER, known=True), Vec3(0, 64, 0))
