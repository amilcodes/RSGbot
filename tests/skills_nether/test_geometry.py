"""Pure geometry of the Nether set pieces (no I/O)."""

import math

import pytest

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import Heading
from rsg.skills.nether.geometry import (
    Frame,
    angle_between,
    bearing_point,
    bunker_plan,
    doorway_cells,
    heading_toward,
    manhattan_legs,
    portal_axis,
    portal_faces,
    probe_points,
    quadrants_from_calc,
    slit_aim,
    step_out_target,
    travel_level,
    two_cell_plan,
)


def test_frame_maps_forward_right_and_up():
    fr = Frame(BlockPos(10, 64, 10), Heading.EAST)
    assert fr.right is Heading.SOUTH  # facing east, south is on the right
    assert fr.at(2, 0, 0) == BlockPos(12, 64, 10)
    assert fr.at(0, 1, 0) == BlockPos(10, 64, 11)
    assert fr.at(1, -1, 2) == BlockPos(11, 66, 9)
    assert fr.local(fr.at(3, -2, 1)) == (3, -2, 1)


@pytest.mark.parametrize("yaw,dx,dz", [(0.0, 0.0, 1.0), (90.0, -1.0, 0.0), (180.0, 0.0, -1.0), (-90.0, 1.0, 0.0)])
def test_bearing_point_follows_f3_yaw(yaw, dx, dz):
    p = bearing_point(Vec3(0, 70, 0), yaw, 10.0)
    assert p.x == pytest.approx(10 * dx, abs=1e-9) and p.z == pytest.approx(10 * dz, abs=1e-9) and p.y == 70


def test_heading_toward_and_angles():
    assert heading_toward(Vec3(0, 0, 0), Vec3(10, 0, 1)) is Heading.EAST
    assert heading_toward(BlockPos(0, 0, 0), BlockPos(0, 0, -9)) is Heading.NORTH
    assert angle_between(170.0, -170.0) == pytest.approx(20.0)


def test_manhattan_legs_longer_axis_first():
    legs = manhattan_legs(Vec3(0.5, 64, 0.5), Vec3(-20.5, 64, 5.5))
    assert legs == [(Heading.WEST, 21), (Heading.SOUTH, 5)]
    assert manhattan_legs(Vec3(0, 0, 0), Vec3(0.4, 0, 0.4)) == []


def test_travel_level_stays_above_the_lava_sea():
    assert travel_level(70, 32, 4) == 70
    assert travel_level(30, 32, 4) == 36


def _calc_value():
    order = []
    for name, cx, cz, d in (("+x+z", 192.0, 192.0, 270.0), ("-x+z", -240.0, 192.0, 310.0), ("+x-z", 192.0, -240.0, 310.0), ("-x-z", -240.0, -240.0, 340.0)):
        order.append({"quadrant": name, "region": [0, 0], "structure_box": [[cx - 184, cz - 184], [cx + 184, cz + 184]], "mean_distance": d, "centre": [cx, cz]})
    return {"entry": [0, 0], "order": order}


def test_probe_points_walk_the_quadrants_in_order():
    quads = quadrants_from_calc(_calc_value())
    assert [q.name for q in quads] == ["+x+z", "-x+z", "+x-z", "-x-z"]
    assert quads[0].contains(100.0, 100.0) and not quads[0].contains(-500.0, 0.0)
    pts = probe_points((0.0, 0.0), quads, 100.0, max_points=50)
    assert pts[0] == ("start", (0.0, 0.0))
    first_q = [p for q, p in pts if q == "+x+z"]
    assert first_q[-1] == pytest.approx((192.0, 192.0))
    steps = [math.dist(a[1], b[1]) for a, b in zip(pts, pts[1:])]
    assert max(steps) <= 100.0 + 1e-6
    assert len(probe_points((0.0, 0.0), quads, 100.0, max_points=4)) == 4
    assert probe_points((0.0, 0.0), quads, 100.0, max_points=1) == [("start", (0.0, 0.0))]


def test_step_out_moves_one_region_away_from_the_entry():
    h, t = step_out_target(Vec3(50, 70, 10), Vec3(0, 70, 0), 432)
    assert h is Heading.EAST and t.x == pytest.approx(482) and t.z == pytest.approx(10)
    h, t = step_out_target(Vec3(0, 70, -60), Vec3(0, 70, 0), 432)
    assert h is Heading.NORTH and t.z == pytest.approx(-492)
    h, _ = step_out_target(Vec3(0, 70, 0), None, 432)
    assert h is Heading.EAST  # at the entry: the ++ direction
    h, t = step_out_target(Vec3(0, 70, 0), None, 100, axis="z", sign=-1)
    assert h is Heading.NORTH and t.z == pytest.approx(-100)


@pytest.mark.parametrize("opening", ["window", "doorway"])
def test_two_cell_plan_cells(opening):
    front = BlockPos(0, 64, 0)
    plan = two_cell_plan(front, Heading.EAST, "back", opening)
    second = BlockPos(-1, 64, 0)
    assert plan.stands == [front, second]
    assert plan.raise_at == front and plan.raise_by_pillar and plan.step_down == second and plan.remove_after == [front]
    opening_cells = [BlockPos(1, 65, 0)] if opening == "window" else [BlockPos(1, 64, 0), BlockPos(1, 65, 0)]
    for c in opening_cells:
        assert c in plan.open and c not in plan.walls
    if opening == "window":
        assert BlockPos(1, 64, 0) in plan.walls  # the sill
    # every horizontal neighbour of the two interior columns at both levels is a wall or an opening
    for col in (front, second):
        for dy in (0, 1):
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                n = col.offset(dx, dy, dz)
                if (n.x, n.z) in {(0, 0), (-1, 0)}:
                    continue
                assert n in plan.walls or n in opening_cells
    assert set(plan.roof) == {BlockPos(0, 66, 0), BlockPos(-1, 66, 0)}
    assert all(c.y == 66 for c in plan.crown_candidates)
    # walls: lowest level first
    ys = [c.y for c in plan.walls]
    assert ys == sorted(ys)


def test_bunker_plan_layout_and_safety_checks():
    spawner = BlockPos(100, 50, 0)
    plan = bunker_plan(spawner, Heading.EAST, gap=2, depth=1)
    assert plan.fight == BlockPos(95, 50, 0)
    assert plan.nook == BlockPos(95, 50, 1)
    assert plan.tunnel == [BlockPos(96, 51, 0)]
    assert plan.window == BlockPos(97, 51, 0)
    assert plan.steps == [BlockPos(96, 50, 0), BlockPos(97, 50, 0)]
    # window outer face at x = 98: two blocks short of the spawner at x = 100
    assert plan.window.x + 1 + plan.spawner_distance == spawner.x
    walls = set(plan.walls())
    interior = set(plan.open_cells())
    assert not walls & interior
    assert plan.fight not in walls and plan.nook not in walls
    for c in plan.tunnel + [plan.window]:
        assert c.offset(0, -1, 0) in walls  # the tunnel and window are 1 high
        assert c.offset(0, 0, -1) in walls and c.offset(0, 0, 1) in walls
    roof = plan.roof()
    assert roof[0] == plan.window.offset(0, 1, 0)  # the lintel first
    assert set(roof) >= {plan.fight.offset(0, 2, 0), plan.nook.offset(0, 2, 0)}
    assert plan.raised_stand() == BlockPos(96, 51, 0)
    # spawn volume: horizontal 4, vertical 1 (fact spawner.spawn_volume): the cell is 4.5 out
    assert plan.outside_spawn_volume(4.0, 1.0)
    assert not bunker_plan(spawner, Heading.EAST, gap=1, depth=1).outside_spawn_volume(4.0, 1.0)
    # blaze melee range 2 (fact): a blaze at the window face is 2.31 + 0.3 away
    assert plan.melee_clear(2.0, 0.3)
    assert not bunker_plan(spawner, Heading.EAST, gap=2, depth=0).melee_clear(2.0, 0.3)
    assert plan.reach_ok(3.0, 0.25)
    assert not bunker_plan(spawner, Heading.EAST, gap=1, depth=2).reach_ok(3.0, 0.25)


@pytest.mark.parametrize("heading", list(Heading))
def test_bunker_plan_any_heading_keeps_the_window_gap(heading):
    spawner = BlockPos(0, 64, 0)
    plan = bunker_plan(spawner, heading, gap=2, depth=1, nook_side=-1)
    f, r, dy = plan.frame.local(spawner)
    assert (f, r, dy) == (5, 0, 0)
    assert plan.frame.local(plan.nook) == (0, -1, 0)


def test_slit_aim_clamps_into_the_window():
    kw = dict(eye_above_floor=1.62, window_distance=2.31, target_width=0.6, target_height=1.8)
    # a blaze dead ahead at eye level: aimed straight at it
    assert slit_aim(0.0, 0.0, 2.6, **kw) == pytest.approx((0.0, 0.0))
    # a blaze a little high: the aim is clamped to the top of the opening but still meets it
    aim = slit_aim(0.0, -14.0, 2.6, **kw)
    assert aim is not None and -14.0 < aim[1] < 0.0
    # far off to the side: no ray through the opening meets it
    assert slit_aim(40.0, 0.0, 2.6, **kw) is None
    assert slit_aim(0.0, -60.0, 2.6, **kw) is None
    assert slit_aim(0.0, 0.0, 0.0, **kw) is None


def test_portal_axis_and_faces():
    cell = BlockPos(0, 64, 0)
    along_x = {cell.offset(-1, 0, 0): True, cell.offset(1, 0, 0): True, cell.offset(0, 0, 1): False, cell.offset(0, 0, -1): False}
    assert portal_axis(cell, along_x) == "x"
    along_z = {cell.offset(0, 0, -1): True, cell.offset(0, 0, 1): True, cell.offset(1, 0, 0): False, cell.offset(-1, 0, 0): False}
    assert portal_axis(cell, along_z) == "z"
    assert portal_axis(cell, {}) is None
    interior = [BlockPos(0, 64, 0), BlockPos(1, 64, 0), BlockPos(0, 65, 0), BlockPos(1, 65, 0)]
    minus, plus = portal_faces(interior, "x")
    assert all(c.z == -1 for c in minus) and all(c.z == 1 for c in plus) and len(plus) == 4
    door = doorway_cells(plus, BlockPos(1, 64, 2))
    assert door == [BlockPos(1, 64, 1), BlockPos(1, 65, 1)]
