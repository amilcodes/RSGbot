"""Pure shelter, chest and bed geometry."""

import math

import pytest

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import BlockFace, Face, Heading
from rsg.skills.survival.geometry import (
    BedSite,
    CellMap,
    ChestShell,
    ShelterPlan,
    bed_sites,
    body_cells_at,
    check_enclosure,
    chest_sites,
    face_between,
    face_distance,
    face_visible_from,
    neighbours,
    roof_order,
    wall_thickness,
)

C = BlockPos(10, 64, -5)


def sealed_map(plan: ShelterPlan) -> CellMap:
    m = CellMap()
    for c in plan.boundary:
        m.set(c, True)
    for c in plan.interior:
        m.set(c, False)
    return m


def test_box_plan_cells():
    p = ShelterPlan(C)
    assert p.width == 3
    assert len(p.interior) == 18 and len(set(p.interior)) == 18
    assert len(p.wall_layer(0)) == 12 and len(p.walls) == 24
    assert len(p.floor) == 9 and len(p.roof) == 9
    assert all(b.y == C.y - 1 for b in p.floor) and all(b.y == C.y + 2 for b in p.roof)
    # no corners in the ring: every wall cell touches the interior through a face
    interior = p.interior_set
    for w in p.walls:
        assert any(n in interior for n in neighbours(w)), w
    assert set(p.boundary).isdisjoint(interior)
    lo, hi = p.interior_bounds()
    assert (lo.x, lo.y, lo.z) == (9, 64, -6) and (hi.x, hi.y, hi.z) == (11, 65, -4)
    assert p.step_down_cell() == C.offset(1, 0, 0)


def test_wall_layer_nearest_first():
    layer = ShelterPlan(C).wall_layer(0)
    d = [abs(b.x - C.x) + abs(b.z - C.z) for b in layer]
    assert d == sorted(d) and d[0] == 2


def test_enclosure_sealed_leak_and_unknown():
    p = ShelterPlan(C)
    m = sealed_map(p)
    start = [C, C.offset(0, 1, 0)]
    chk = check_enclosure(start, m.solid, p.region)
    assert chk.sealed is True and chk.interior_volume == 18
    # one wall cell open: the pocket leaks out of the region
    hole = p.wall_layer(1)[0]
    m.set(hole, False)
    chk = check_enclosure(start, m.solid, p.region)
    assert chk.sealed is False and chk.leaks
    # unknown instead of open: undecided (fail closed by the caller)
    m.forget(hole)
    chk = check_enclosure(start, m.solid, p.region)
    assert chk.sealed is None and hole in chk.unknown
    # a solid pillar in the interior keeps it sealed
    m.set(hole, True)
    m.set(C, True)
    chk = check_enclosure([C.offset(1, 0, 0)], m.solid, p.region)
    assert chk.sealed is True and chk.interior_volume == 17


def test_enclosure_cell_cap_is_a_leak():
    big = frozenset(BlockPos(x, 64, z) for x in range(-20, 21) for z in range(-20, 21))
    chk = check_enclosure([BlockPos(0, 64, 0)], lambda c: False if c in big else True, big, max_cells=10)
    assert chk.sealed is False


def test_roof_order_chains_from_a_seed_and_keeps_last():
    p = ShelterPlan(C)
    seed = p.crown[0]
    q_roof = p.step_down_cell().offset(0, 2, 0)
    p_roof = C.offset(0, 2, 0)
    order = roof_order(p, [seed], last=[q_roof, p_roof])
    assert order[-2:] == [q_roof, p_roof] and sorted(order, key=str) == sorted(p.roof, key=str)
    solid = {seed}
    for cell in order[:-2]:
        assert any(n in solid for n in neighbours(cell)), cell
        solid.add(cell)


def test_roof_order_unreachable_cells_go_last():
    p = ShelterPlan(C)
    order = roof_order(p, [])
    assert len(order) == 9  # nothing chains without a seed; all returned for the caller to fail


def test_wall_thickness():
    p = ShelterPlan(C)
    m = sealed_map(p)
    assert wall_thickness(p, m.solid) == 1
    for w in p.walls:  # a second ring outside
        dx = int(math.copysign(1, w.x - C.x)) if abs(w.x - C.x) > 1 else 0
        dz = int(math.copysign(1, w.z - C.z)) if abs(w.z - C.z) > 1 else 0
        m.set(w.offset(dx, 0, dz), True)
    assert wall_thickness(p, m.solid) == 2


def test_chest_shell_order_and_stand():
    sh = ChestShell(BlockPos(0, 70, 2), Heading.NORTH)
    assert sh.access_cell == BlockPos(0, 70, 1)
    assert sh.stand == BlockPos(0, 70, 0)
    assert sh.shell[-1] == sh.access_cell and sh.shell[3] == sh.top
    assert len(set(sh.shell)) == 5 and sh.floor == BlockPos(0, 69, 2)
    assert sh.chest not in sh.shell


def test_chest_sites_ring_order():
    sites = chest_sites(BlockPos(0, 0, 0), min_r=2, max_r=3)
    assert all(max(abs(s.x), abs(s.z)) in (2, 3) for s in sites)
    assert max(abs(sites[0].x), abs(sites[0].z)) == 2


def test_bed_sites_current_heading_first():
    sites = bed_sites(BlockPos(0, 64, 0), facing_yaw=90.0)  # facing west
    assert sites[0].heading is Heading.WEST and sites[0].foot == BlockPos(-1, 64, 0) and sites[0].head == BlockPos(-2, 64, 0)
    s = BedSite(BlockPos(0, 64, 1), Heading.SOUTH)
    assert s.floors == (BlockPos(0, 63, 1), BlockPos(0, 63, 2)) and s.headroom == BlockPos(0, 65, 2)


def test_face_visibility_and_distance():
    eye = Vec3(0.5, 65.62, 0.5)
    floor = BlockFace(BlockPos(0, 63, 2), Face.UP)
    assert face_visible_from(eye, floor)
    assert not face_visible_from(eye, BlockFace(BlockPos(0, 65, 2), Face.UP))  # top face above the eye
    assert face_visible_from(eye, BlockFace(BlockPos(0, 65, 2), Face.NORTH))
    assert not face_visible_from(eye, BlockFace(BlockPos(0, 65, 2), Face.SOUTH))
    d = face_distance(eye, floor)
    assert d == pytest.approx(math.dist((0.5, 65.62, 0.5), (0.5, 64.0, 2.0)))
    assert face_between(BlockPos(0, 63, 2), BlockPos(0, 64, 2)) is Face.UP
    with pytest.raises(ValueError):
        face_between(BlockPos(0, 0, 0), BlockPos(1, 1, 0))


def test_body_cells():
    assert body_cells_at(Vec3(0.5, 64.0, 0.5), 0.6, 1.8) == {BlockPos(0, 64, 0), BlockPos(0, 65, 0)}
    straddle = body_cells_at(Vec3(1.0, 64.0, 0.5), 0.6, 1.8)
    assert BlockPos(0, 64, 0) in straddle and BlockPos(1, 65, 0) in straddle


def test_cell_map():
    m = CellMap()
    assert m.solid(C) is None
    m.set(C, True, "minecraft:stone")
    assert m.solid(C) is True and m.ids[C] == "minecraft:stone"
    assert m.known([C, C.offset(1, 0, 0)]) == {C: True, C.offset(1, 0, 0): None}
    m.forget(C)
    assert m.solid(C) is None
