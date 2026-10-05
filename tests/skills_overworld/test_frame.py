"""Pure frame geometry: cells, cast order, water contacts, scaffold lists, site search."""

import pytest

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import Face, Heading
from rsg.skills.portal.frame import (
    CellRole,
    FramePlan,
    FrameSite,
    candidate_sites,
    contact_touches,
    horizontal_gap,
    plan_cells,
    site_ok,
    water_contact,
)

FRONTS = [Heading.NORTH, Heading.SOUTH, Heading.EAST, Heading.WEST]


def plan_for(front: Heading = Heading.NORTH, **kw) -> FramePlan:
    along = Heading.of_delta(-front.dz, front.dx)
    return FramePlan(FrameSite(BlockPos(10, 63, 20), along, front), **kw)


@pytest.mark.parametrize("front", FRONTS)
def test_local_world_round_trip(front):
    p = plan_for(front)
    for u in range(-2, 6):
        for v in range(-1, 6):
            for w in range(-5, 3):
                c = p.site.cell(u, v, w)
                assert p.site.local(c) == (u, v, w)


def test_site_rejects_parallel_headings():
    with pytest.raises(ValueError):
        FrameSite(BlockPos(0, 0, 0), Heading.NORTH, Heading.SOUTH)


@pytest.mark.parametrize("front", FRONTS)
def test_front_is_toward_the_front_heading(front):
    p = plan_for(front)
    o = p.site.origin
    c = p.site.cell(0, 0, -1)
    assert (c.x - o.x, c.z - o.z) == (front.dx, front.dz)
    assert p.site.front_face is front.face


def test_ten_frame_cells_and_roles():
    p = plan_for()
    cells = p.frame_cells()
    assert len(cells) == 10 == p.obsidian_needed
    assert set(cells) == {"B1", "B2", "L1", "L2", "L3", "R1", "R2", "R3", "T1", "T2"}
    assert all(p.role(c) is CellRole.FRAME for c in cells.values())
    assert all(p.role(c) is CellRole.CORNER for c in p.corners())
    assert all(p.role(c) is CellRole.INTERIOR for c in p.interior_cells())
    assert len(p.interior_cells()) == 6
    assert p.role(p.site.cell(1, 1, -1)) is None


def test_larger_interior_scales_the_frame():
    p = plan_for(interior=(3, 4))
    assert p.obsidian_needed == 14 == len(p.frame_cells())
    assert len(p.cast_steps()) == 14


@pytest.mark.parametrize("front", FRONTS)
def test_every_contact_touches_on_a_side_or_the_top_and_is_cast_later(front):
    p = plan_for(front)
    steps = p.cast_steps()
    assert len(steps) == 10
    order = [s.target for s in steps]
    for i, st in enumerate(steps):
        t, c = p.at(*st.target), p.at(*st.contact)
        assert contact_touches(t, c), st
        assert c != t.offset(0, -1, 0)  # never only underneath
        if st.contact in order:
            assert order.index(st.contact) > i, f"{st.label}'s contact is cast before it"
        wc = water_contact(t, [c])
        assert wc.ready and not wc.water_only_below


def test_cast_order_is_bottom_left_right_top():
    labels = [s.label for s in plan_for().cast_steps()]
    assert labels == ["B1", "B2", "L1", "L2", "L3", "R1", "R2", "R3", "T1", "T2"]


def test_water_contact_rules():
    t = BlockPos(0, 64, 0)
    assert water_contact(t, [t]).ready  # in the cell
    assert water_contact(t, [t.offset(1, 0, 0)]).ready  # beside
    assert water_contact(t, [t.offset(0, 1, 0)]).ready  # on top
    below = water_contact(t, [t.offset(0, -1, 0)])
    assert not below.ready and below.water_only_below
    both = water_contact(t, [t.offset(0, -1, 0), t.offset(0, 0, 1)])
    assert both.ready and not both.water_only_below
    far = water_contact(t, [t.offset(2, 0, 0), t.offset(1, 1, 0)])
    assert not far.water_in_or_beside and not far.water_only_below
    assert set(below.payload()) == {"water_in_or_beside", "water_only_below"}


def test_trench_wall_and_stands():
    p = plan_for()
    assert len(p.trench()) == 3  # B1, B2 and the right corner (the last bottom contact)
    assert all(p.site.local(c)[1] == 0 for c in p.trench())
    wall = p.back_wall()
    assert len(wall) == 16 and all(p.site.local(c)[2] == 1 for c in wall)
    assert set(p.low_wall()) | set(p.high_wall()) == set(wall)
    assert all(p.site.local(c)[1] <= 2 for c in p.low_wall())
    assert all(p.site.local(c)[1] in (3, 4) for c in p.high_wall())
    assert [p.site.local(s) for s in p.stands()] == [(u, 1, -1) for u in range(4)]
    assert p.pillar_stand() in p.stands()
    # the light face is inside the frame, on top of B1
    lf = p.light_face()
    assert lf.face is Face.UP and lf.block == p.label_cell("B1") and p.role(lf.adjacent) is CellRole.INTERIOR


def test_pits_only_with_a_reservoir_and_apart():
    p = plan_for()
    r, park = p.reservoir_cell(), p.parking_cell()
    assert p.pits() == [r, park]
    assert max(abs(r.x - park.x), abs(r.z - park.z)) >= 2  # water never beside the lava pit
    assert p.solid_after_dig(r) == [r.offset(0, -1, 0)]
    assert p.solid_after_dig(p.trench()[0]) == [p.trench()[0].offset(0, -1, 0)]
    q = plan_for(reservoir=False)
    assert q.pits() == []
    assert set(q.pits()).isdisjoint(plan_cells(q))


def test_back_and_alternative_faces():
    p = plan_for()
    b1 = p.label_cell("B1")
    bf = p.back_face(b1)
    assert bf.adjacent == b1 and bf.face is p.site.front_face
    solid = {bf.block: True, b1.offset(0, -1, 0): True}
    faces = p.faces_into(b1, solid.get)
    assert faces[0] == bf and faces[1].face is Face.UP
    assert p.faces_into(b1, {}.get) == []


def test_describe_round_trip():
    p = plan_for(Heading.WEST, reservoir=False, pillar_u=2)
    q = FramePlan.from_attrs(p.describe())
    assert q.site == p.site and q.reservoir is False and q.pillar_u == 2 and q.interior == p.interior


def test_site_ok_keeps_off_lava():
    p = plan_for()
    lava_far = [BlockPos(p.site.origin.x + 1, 62, p.site.origin.z - 12)]
    assert site_ok(p, lava_far, stand_gap=2.5)
    near_stand = p.stands()[0]
    lava_near = [BlockPos(near_stand.x, 62, near_stand.z)]
    assert not site_ok(p, lava_near, stand_gap=2.5)
    beside_res = p.reservoir_cell()
    assert not site_ok(p, [BlockPos(beside_res.x + 1, beside_res.y, beside_res.z)], stand_gap=2.5)


def test_candidate_sites_face_the_pool_and_keep_the_margin():
    pool = [BlockPos(x, 63, z) for x in range(0, 4) for z in range(0, 3)]
    sites = candidate_sites(pool, 64, near=Vec3(-5, 64, 1))
    assert sites
    for p in sites:
        assert site_ok(p, pool, stand_gap=2.5)
        assert p.site.origin.y == 63  # bottom row in the trench, one under the floor
        # every stand keeps the gap from the pool
        for s in p.stands():
            feet = Vec3(s.x + 0.5, float(s.y), s.z + 0.5)
            assert min(horizontal_gap(feet, l) for l in pool) >= 2.5
        # the front faces the pool: stepping forward from the plane gets closer to it
        mid = p.at(1, 1, 0)
        ahead = p.at(1, 1, -3)
        c = Vec3(2.0, 63, 1.5)
        assert Vec3(ahead.x + 0.5, 63, ahead.z + 0.5).horizontal_distance(c) < Vec3(mid.x + 0.5, 63, mid.z + 0.5).horizontal_distance(c)


def test_no_sites_without_lava():
    assert candidate_sites([], 64) == []
