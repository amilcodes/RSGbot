"""Nether portal frames, lighting, linking; end portal frames and the End; credits."""

import pytest

from rsg.bodies.sim.chunks import META_EYE
from rsg.bodies.sim.scenarios import build_scenario
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, run_until, set_block
from rsg.core.body import KeyState
from rsg.core.units import Dimension, Vec3, facing_to

OW, NE, END = Dimension.OVERWORLD, Dimension.NETHER, Dimension.END


def _frame(w, x0, y0, z0, *, corners=False, width=2, height=3):
    for i in range(1, width + 1):
        set_block(w, x0 + i, y0, z0, "minecraft:obsidian")
        set_block(w, x0 + i, y0 + height + 1, z0, "minecraft:obsidian")
    for j in range(1, height + 1):
        set_block(w, x0, y0 + j, z0, "minecraft:obsidian")
        set_block(w, x0 + width + 1, y0 + j, z0, "minecraft:obsidian")
    if corners:
        for (dx, dy) in ((0, 0), (width + 1, 0), (0, height + 1), (width + 1, height + 1)):
            set_block(w, x0 + dx, y0 + dy, z0, "minecraft:obsidian")


def _light(w, x, y, z):
    give(w, ("minecraft:flint_and_steel", 1))
    w.player.inventory.selected = w.player.inventory.find(lambda s: s.item == "minecraft:flint_and_steel")
    p = w.player
    f = facing_to(Vec3(*p.eye()), Vec3(x + 0.5, y + 0.98, z + 0.5))
    p.yaw, p.pitch = f.yaw, f.pitch
    w.press_use()
    w.release_use()


def test_ten_obsidian_frame_without_corners_lights_and_counts_obsidian():
    w = flat_world(1)
    _frame(w, 2, 69, 3)
    place_player(w, 3.5, 70, 1.5)
    _light(w, 3, 69, 3)
    assert w.events("portal_lit")
    assert w.block_name(OW, 3, 70, 3) == "minecraft:nether_portal" and w.block_name(OW, 4, 72, 3) == "minecraft:nether_portal"
    assert int(w.rules.value("portal.frame")["obsidian_without_corners"]) == 10


def test_incomplete_frame_only_makes_fire():
    w = flat_world(2)
    _frame(w, 2, 69, 3)
    set_block(w, 5, 71, 3, "minecraft:cobblestone")
    place_player(w, 3.5, 70, 1.5)
    _light(w, 3, 69, 3)
    assert not w.events("portal_lit") and w.block_name(OW, 3, 70, 3) == "minecraft:fire"


def test_travel_links_to_the_same_nether_portal_and_back():
    w = flat_world(3)
    _frame(w, 2, 69, 3)
    place_player(w, 3.5, 70, 1.5)
    _light(w, 3, 69, 3)
    place_player(w, 3.5, 70, 3.5)
    w.run(int(w.rules.player["portal_wait_ticks"]) + 1)
    assert w.player.dim is NE
    nether_anchor = (int(w.player.x), int(w.player.y), int(w.player.z))
    assert abs(w.player.x - 3.5 / 8) < 20 and abs(w.player.z - 3.5 / 8) < 20
    w.run(200)
    assert w.player.dim is NE  # standing still in the arrival portal does not bounce back
    w.action_set_keys(KeyState(back=True))
    w.run(6)
    w.action_set_keys(KeyState(forward=True))
    w.run(6)
    w.action_set_keys(KeyState())
    w.run(int(w.rules.player["portal_wait_ticks"]) + 2)
    assert w.player.dim is OW and abs(w.player.x - 3.5) < 2 and abs(w.player.z - 3.5) < 2
    assert len([p for p in w.portals if p.dim is NE]) == 1


def test_breaking_the_frame_breaks_the_portal():
    w = flat_world(4)
    _frame(w, 2, 69, 3)
    place_player(w, 3.5, 70, 1.5)
    _light(w, 3, 69, 3)
    w.remove_block(OW, 2, 71, 3)
    assert w.block_name(OW, 3, 71, 3) == "minecraft:air" and w.events("portal_broken")


def test_filling_twelve_frames_activates_the_end_portal_and_entering_reaches_the_platform():
    w = build_scenario("stronghold_portal_room", seed=3)
    cx, y, cz = w.scenario_meta["portal_center"]
    st = w.store(OW)
    ring = [(cx + i, cz - 2) for i in (-1, 0, 1)] + [(cx + i, cz + 2) for i in (-1, 0, 1)] + [(cx - 2, cz + i) for i in (-1, 0, 1)] + [(cx + 2, cz + i) for i in (-1, 0, 1)]
    assert all(w.block_name(OW, fx, y, fz) == "minecraft:end_portal_frame" for fx, fz in ring)
    prefilled = sum(1 for fx, fz in ring if st.get_meta(fx, y, fz) & META_EYE)
    assert prefilled == w.scenario_meta["prefilled"]
    p = w.player
    inv = p.inventory
    inv.selected = inv.find(lambda s: s.item == "minecraft:ender_eye")
    for fx, fz in ring:
        if st.get_meta(fx, y, fz) & META_EYE:
            continue
        p.x, p.y, p.z = fx + 0.5, float(y + 1), fz + 0.5 + (-1.0 if fz < cz else 1.0)
        f = facing_to(Vec3(*p.eye()), Vec3(fx + 0.5, y + 0.8, fz + 0.5))
        p.yaw, p.pitch = f.yaw, f.pitch
        w.press_use()
        w.release_use()
    assert w.frames_filled(OW, (cx, y, cz)) == 12 and w.events("end_portal_activated")
    assert w.block_name(OW, cx, y, cz) == "minecraft:end_portal"
    p.x, p.y, p.z = cx + 0.5, float(y), cz + 0.5
    w.run(2)
    (px, py, pz), facing = w.rules.end_platform
    assert p.dim is END and (p.x, p.y, p.z) == (px, py, pz) and facing == "west" and p.yaw == 90.0
    assert w.block_name(END, int(px), int(py) - 1, int(pz)) == "minecraft:obsidian"
    assert w.dragon is not None and len([e for e in w.entities.values() if e.kind == "end_crystal"]) == 10


def test_end_pillars_follow_the_facts():
    w = build_scenario("end_crystals", seed=1)
    pil = w.rules.end_pillars
    assert len(w.end_gen.pillars) == pil["count"]
    import math

    for p in w.end_gen.pillars:
        assert abs(math.hypot(p["x"], p["z"]) - pil["ring_radius"]) <= 1.0
        assert w.block_name(END, p["x"], p["top"], p["z"]) == "minecraft:obsidian"
    caged = sorted(p["top"] for p in w.end_gen.pillars if p["caged"])
    assert caged == sorted(pil["caged_tops_y"])
