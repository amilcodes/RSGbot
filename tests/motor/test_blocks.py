"""Break and place on SimBody: F3-verified results, hard-safety refusals, lava exposure."""

from rsg.bodies.sim.testkit import fill, flat_world, give, set_block
from rsg.core.outcome import OutcomeStatus
from rsg.core.provenance import Provenance
from rsg.core.units import BlockPos, Dimension, Facing
from rsg.motor import BlockFace, Face
from rsg.motor.primitives.blocks import CellState

PICK = "minecraft:stone_pickaxe"


def _name(w, x, y, z):
    return w.block_name(w.player.dim, x, y, z)


async def test_break_target_is_verified_by_the_targeted_block(rig):
    w = flat_world(seed=1)
    give(w, (PICK, 1))
    set_block(w, 0, 70, 2, "minecraft:stone")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool=PICK)
    assert res.ok, res
    assert _name(w, 0, 70, 2) == "minecraft:air"
    assert res.data["block_id"] == "minecraft:stone" and not res.data["lava_exposed"]
    # only post-break evidence counts (the pre-attack reading is never success evidence)
    assert len(res.evidence) == 1 and all(e.provenance is Provenance.SIM for e in res.evidence)
    assert res.evidence[0].after == "empty"
    out = res.to_outcome(r.ctx.call)
    assert out.status is OutcomeStatus.SUCCEEDED


async def test_never_underfoot_or_overhead(rig):
    w = flat_world(seed=1)
    set_block(w, 0, 72, 0, "minecraft:stone")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 69, 0))
    assert not res.ok and res.reason == "motor.refused_underfoot"
    res = await r.m.blocks.break_target(BlockPos(0, 72, 0))
    assert not res.ok and res.reason == "motor.refused_overhead"
    assert _name(w, 0, 69, 0) == "minecraft:stone" and _name(w, 0, 72, 0) == "minecraft:stone"
    assert r.h.world.player.y == 70.0


async def test_straddling_player_protects_both_supporting_blocks(rig):
    from rsg.bodies.sim.testkit import place_player

    w = flat_world(seed=1)
    place_player(w, 0.95, 70.0, 0.5)
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(1, 69, 0))
    assert not res.ok and res.reason == "motor.refused_underfoot"


async def test_out_of_reach_and_unbreakable(rig):
    w = flat_world(seed=1)
    set_block(w, 0, 70, 9, "minecraft:stone")
    set_block(w, 0, 70, 2, "minecraft:bedrock")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 9))
    assert not res.ok and res.reason == "motor.out_of_reach"
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2))
    assert not res.ok and res.reason == "motor.unbreakable"
    assert _name(w, 0, 70, 2) == "minecraft:bedrock"


async def test_target_occluded(rig):
    w = flat_world(seed=1)
    fill(w, -1, 70, 2, 1, 71, 2, "minecraft:stone")
    set_block(w, 0, 70, 3, "minecraft:dirt")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 3))
    assert not res.ok and res.reason == "motor.target_occluded"
    assert _name(w, 0, 70, 3) == "minecraft:dirt"


async def test_guarded_blocks_in_the_nether(rig):
    w = flat_world(seed=1, dim=Dimension.NETHER, floor="minecraft:netherrack")
    give(w, (PICK, 1))
    set_block(w, 0, 70, 2, "minecraft:gold_block")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool=PICK)
    assert not res.ok and res.reason == "motor.refused_guarded_block"
    assert _name(w, 0, 70, 2) == "minecraft:gold_block"
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool=PICK, allow_guarded=True)
    assert res.ok, res


async def test_lava_behind_a_broken_block_is_reported(rig):
    w = flat_world(seed=1)
    give(w, (PICK, 1))
    set_block(w, 0, 70, 1, "minecraft:stone")
    set_block(w, 0, 70, 2, "minecraft:lava")
    fill(w, -1, 70, 3, 1, 71, 3, "minecraft:stone")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 1), tool=PICK)
    assert res.ok and res.data["lava_exposed"], res
    assert res.data["lava"]


async def test_falling_gravel_column_is_cleared(rig):
    w = flat_world(seed=1)
    fill(w, 0, 70, 2, 0, 72, 2, "minecraft:gravel")
    give(w, ("minecraft:stone_shovel", 1))
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool="minecraft:stone_shovel")
    assert res.ok, res
    assert _name(w, 0, 70, 2) == "minecraft:air"  # the gravel above fell in and was mined too
    assert [_name(w, 0, y, 2) for y in (71, 72)] == ["minecraft:air", "minecraft:air"]


async def test_place_on_a_face_is_verified(rig):
    w = flat_world(seed=1)
    give(w, ("minecraft:cobblestone", 10))
    r = await rig(w)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:cobblestone")
    assert res.ok, res
    assert _name(w, 0, 70, 2) == "minecraft:cobblestone"
    assert res.data["count_verified"] and res.deltas[0].delta == -1
    assert {e.kind.value for e in res.evidence} == {"reading", "inventory_read"}
    # against a side face too (the north face faces the player)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 70, 2), Face.NORTH), "minecraft:cobblestone")
    assert res.ok, res
    assert _name(w, 0, 70, 1) == "minecraft:cobblestone"
    # a face the eye cannot see is never clicked
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 70, 1), Face.WEST), "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.face_not_hit"


async def test_place_refusals(rig):
    w = flat_world(seed=1, dim=Dimension.NETHER, floor="minecraft:netherrack")
    give(w, ("minecraft:white_bed", 1), ("minecraft:oak_planks", 4), ("minecraft:cobblestone", 4))
    set_block(w, 1, 69, 4, "minecraft:lava")
    set_block(w, -2, 70, 2, "minecraft:netherrack")
    r = await rig(w)
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:white_bed")
    assert not res.ok and res.reason == "motor.refused_bed_dimension"
    await r.m.aim.look_to(Facing(0.0, 40.0))  # lava in view
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:oak_planks")
    assert not res.ok and res.reason == "motor.refused_flammable_near_lava"
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:crimson_planks")
    assert not res.ok and res.reason == "motor.item_missing"  # not flammable: refused only for lack of the item
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 0), Face.UP), "minecraft:cobblestone")
    assert not res.ok and res.reason == "motor.place_blocked_by_player"
    res = await r.m.blocks.place_on(BlockFace(BlockPos(-2, 69, 2), Face.UP), "minecraft:cobblestone")
    assert not res.ok and res.reason in ("motor.place_cell_occupied", "motor.face_not_hit", "motor.target_occluded")
    assert _name(w, -2, 70, 2) == "minecraft:netherrack"
    res = await r.m.blocks.place_on(BlockFace(BlockPos(0, 69, 2), Face.UP), "minecraft:diamond_sword")
    assert not res.ok and res.reason == "motor.refused_sword"


async def test_probe_cell_states(rig):
    w = flat_world(seed=1)
    set_block(w, 0, 70, 2, "minecraft:stone")
    set_block(w, 2, 70, 2, "minecraft:water")
    fill(w, 1, 69, 3, 3, 69, 3, "minecraft:stone")
    r = await rig(w)
    assert (await r.m.blocks.probe(BlockPos(0, 70, 2))).state is CellState.SOLID
    assert (await r.m.blocks.probe(BlockPos(-2, 70, 2))).state is CellState.EMPTY
    p = await r.m.blocks.probe(BlockPos(2, 70, 2))
    assert p.state is CellState.FLUID and "water" in p.block_id


async def test_break_through_a_chosen_face(rig):
    w = flat_world(seed=1)
    give(w, (PICK, 1))
    set_block(w, 0, 70, 2, "minecraft:stone")
    set_block(w, 0, 70, 3, "minecraft:stone")
    r = await rig(w)
    res = await r.m.blocks.break_target(BlockFace(BlockPos(0, 70, 3), Face.SOUTH), tool=PICK)
    assert not res.ok and res.reason == "motor.face_not_hit"  # the far face is never visible
    res = await r.m.blocks.break_target(BlockFace(BlockPos(0, 70, 2), Face.UP), tool=PICK)
    assert res.ok and res.data["face"] == "up", res


async def test_breaking_a_block_already_under_the_crosshair_does_not_re_aim(rig):
    """Micro-bench T1 2026-10-06: a log was re-aimed to 0.3 degrees three times between reaching
    it and the first hit. A break keeps a crosshair F3 already shows on the block."""
    from rsg.motor.primitives.blocks import aim_at_block

    w = flat_world(seed=1)
    give(w, (PICK, 1))
    set_block(w, 0, 70, 2, "minecraft:stone")
    r = await rig(w)
    s, _ = await aim_at_block(r.mc, BlockPos(0, 70, 2))
    assert s.targeted_block == BlockPos(0, 70, 2)
    looks: list = []
    original = r.mc.body.look

    async def look(*a, **k):
        looks.append(a)
        return await original(*a, **k)

    r.mc.body.look = look
    s2, _ = await aim_at_block(r.mc, BlockPos(0, 70, 2), accept_current=True)
    assert s2.targeted_block == BlockPos(0, 70, 2) and looks == []
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2), tool=PICK)
    assert res.ok and looks == []


async def test_an_entity_under_the_crosshair_stops_the_break_at_once(rig, monkeypatch):
    """Live 2026-10-25 EC2 i1: a villager between the player and a spruce log took every attack; four breaks held 600
    ticks each and the pilot gave up on the trees. F3's Targeted Entity now stops the break before any hold."""
    from rsg.motor.sense import Snapshot

    w = flat_world(seed=1)
    set_block(w, 0, 70, 2, "minecraft:oak_log")
    r = await rig(w)
    monkeypatch.setattr(Snapshot, "targeted_entity", property(lambda self: "minecraft:villager"))
    t0 = w.tick
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2))
    assert not res.ok and res.reason == "motor.entity_in_way", res
    assert "villager" in res.detail and _name(w, 0, 70, 2) == "minecraft:oak_log"
    assert w.tick - t0 < 40  # no 600-tick hold


async def test_a_break_right_after_a_screen_lets_the_attack_cooldown_clear(rig):
    """Vanilla 1.16 keeps attackCooldown at 10000 while a screen is open and clears it only on a tick with attack up.
    Under lockstep a screen can close with no tick after it; live 2026-10-25 EC2 i1, a hold started then dug nothing for
    600 ticks, six times, each right after an inventory, crafting or chest screen (a plain attack straight after worked)."""
    w = flat_world(seed=1)
    set_block(w, 0, 70, 2, "minecraft:oak_log")
    r = await rig(w)
    from rsg.motor.primitives.blocks import aim_at_block

    await aim_at_block(r.mc, BlockPos(0, 70, 2))  # the crosshair already on it: the break keeps the aim, no tick
    w.player.attack_cooldown = 10000  # a screen just closed, no tick since
    res = await r.m.blocks.break_target(BlockPos(0, 70, 2))
    assert res.ok, res
    assert _name(w, 0, 70, 2) == "minecraft:air"
