"""Pure geometry of the endgame set pieces (no I/O)."""

import math

import pytest

from rsg.core.units import BlockPos, Vec3, wrap_degrees
from rsg.skills.endgame import geometry as G
from rsg.skills.endgame.careful import plan_cells, standing_cell

# --- bearings and chunks -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("yaw", [-180.0, -135.0, -90.0, -10.0, 0.0, 45.0, 90.0, 170.0])
def test_point_along_and_bearing_round_trip(yaw):
    x, z = G.point_along(10.0, -5.0, yaw, 300.0)
    assert math.hypot(x - 10.0, z + 5.0) == pytest.approx(300.0)
    assert G.angle_between(G.bearing_to(10.0, -5.0, x, z), yaw) < 1e-6


def test_f3_yaw_convention():
    # F3: yaw 0 faces +Z (south), 90 faces -X (west)
    assert G.point_along(0, 0, 0.0, 1.0) == pytest.approx((0.0, 1.0))
    assert G.point_along(0, 0, 90.0, 1.0) == pytest.approx((-1.0, 0.0))
    assert G.bearing_to(0, 0, 0, -5) == pytest.approx(180.0) or G.bearing_to(0, 0, 0, -5) == pytest.approx(-180.0)


def test_baseline_is_perpendicular_to_the_bearing():
    for side in (1, -1):
        x, z = G.baseline_point(0.0, 0.0, 30.0, 300.0, side)
        b = G.bearing_to(0.0, 0.0, x, z)
        assert G.angle_between(b, 30.0) == pytest.approx(90.0)
    r = G.baseline_point(0.0, 0.0, 0.0, 10.0, 1)
    l = G.baseline_point(0.0, 0.0, 0.0, 10.0, -1)
    assert r == pytest.approx((-l[0], -l[1]))


def test_chunks_and_the_dig_spot():
    assert G.chunk_of(0.0, 0.0) == (0, 0)
    assert G.chunk_of(-0.1, 15.9) == (-1, 0)
    assert G.chunk_of(-16.0, -17.0) == (-1, -2)
    # chunk-relative (3, 3), cell centre
    assert G.dig_spot((5, -3), (3, 3)) == (83.5, -44.5)
    assert G.dig_spot((-1, 0), (3, 3)) == (-12.5, 3.5)


# --- the frame ring ----------------------------------------------------------------------------------------------


def test_frame_ring_has_twelve_cells_around_the_interior():
    ring = G.frame_ring((10, 20), 30)
    assert len(ring) == len(set(ring)) == 12
    interior = set(G.ring_interior((10, 20), 30))
    assert len(interior) == 9 and not (interior & set(ring))
    for c in ring:
        assert max(abs(c.x - 10), abs(c.z - 20)) == 2 and min(abs(c.x - 10), abs(c.z - 20)) <= 1


def test_fit_frame_ring_full_and_partial():
    ring = G.frame_ring((4, -7), 12)
    assert G.fit_frame_ring(ring) == ((4, -7), 12, 12)
    # one side alone fits a ring on either side of it: the player's own column decides
    side = [c for c in ring if c.x == 6]
    fit = G.fit_frame_ring(side, outside=[(8, -7)])
    assert fit is not None and fit[0] == (4, -7) and fit[2] == 3
    fit2 = G.fit_frame_ring(side, outside=[(4, -7)])  # standing where the west ring would be
    assert fit2 is not None and fit2[0] == (8, -7)
    # a known inside point wins ties
    assert G.fit_frame_ring(side, prefer=(4.5, -6.5))[0] == (4, -7)
    # seen from outside, the ring lies beyond the near side
    assert G.fit_frame_ring(side, viewer=(12.0, -6.5))[0] == (4, -7)
    assert G.fit_frame_ring([]) is None
    # the majority level wins over a stray cell
    stray = ring[:6] + [BlockPos(4, 13, -7)]
    assert G.fit_frame_ring(stray)[1] == 12


# --- room scans ------------------------------------------------------------------------------------------------------


def scan_box(px, pz, half_x, half_z, doors=(), *, step=10.0, corridor=8.0, far=None):
    """Horizontal range scan from (px, pz) inside an axis-aligned room centred on (0, 0).

    ``doors``: (axis_yaw, lateral_centre, width) openings in the wall on that side; rays through
    them run ``corridor`` blocks farther (or ``far`` = no target)."""
    rays = []
    n = int(round(360.0 / step))
    for k in range(n):
        yaw = wrap_degrees(k * step)
        dx, dz = G.direction_xz(yaw)
        best = math.inf
        for axis, wall in ((-90.0, half_x), (90.0, half_x), (0.0, half_z), (180.0, half_z)):
            ax, az = G.direction_xz(axis)
            along = dx * ax + dz * az
            if along <= 1e-9:
                continue
            pos_along = px * ax + pz * az
            t = (wall - pos_along) / along
            hx, hz = px + dx * t, pz + dz * t
            lateral = hx * (-az) + hz * ax  # coordinate along the wall
            extra = 0.0
            for d_axis, centre, width in doors:
                if G.angle_between(d_axis, axis) < 1.0 and abs(lateral - centre) <= width / 2.0:
                    extra = None if far is None else corridor
            if extra is None:
                t = None
            elif extra:
                t = t + corridor / along
            if t is None:
                best = None
                break
            best = min(best, t)
        rays.append(G.ScanRay(yaw, best))
    return rays


def test_axis_exits_find_the_doorways():
    # a 9x9 room (walls 4.5 from the centre), doorways south (+Z) and west (-X)
    rays = scan_box(0.3, -0.4, 4.5, 4.5, doors=((0.0, 0.0, 3.0), (90.0, 0.0, 3.0)), corridor=10.0, far=None)
    exits = G.axis_exits(rays, far=20.0, min_extra=2.0)
    yaws = sorted(round(e.yaw) for e in exits)
    assert yaws == [0, 90]
    for e in exits:
        assert e.wall_distance == pytest.approx(4.5 + (0.4 if e.yaw == 0 else 0.3), abs=0.6)


def test_axis_exits_ignore_a_closed_room():
    rays = scan_box(0.0, 0.0, 3.5, 5.5)
    assert G.axis_exits(rays, far=20.0, min_extra=2.0) == []
    walls = G.axis_walls(rays, far=20.0)
    assert walls[0.0] == pytest.approx(5.5, abs=0.3) and walls[90.0] == pytest.approx(3.5, abs=0.3)


def test_room_center_from_off_centre_walls():
    rays = scan_box(1.5, -2.0, 4.5, 4.5)
    walls = G.axis_walls(rays, far=20.0)
    cx, cz = G.room_center(1.5, -2.0, walls)
    assert (cx, cz) == pytest.approx((0.0, 0.0), abs=0.3)


def test_find_exits_and_centroid():
    rays = scan_box(0.0, 0.0, 4.5, 4.5, doors=((180.0, 0.0, 3.0),), corridor=10.0, far=1)
    ex = G.find_exits(rays, far=20.0, min_extra=2.0)
    assert len(ex) == 1 and G.angle_between(ex[0].yaw, 180.0) < 15.0
    assert G.scan_centroid((0.0, 0.0), rays, clip=5.0) == pytest.approx((0.0, 0.0), abs=0.6)


def test_indentations_are_local_bumps_only():
    rays = [G.ScanRay(float(k * 10), 4.0) for k in range(36)]
    rays[9] = G.ScanRay(90.0, 5.0)  # a one-block recess
    rays[20] = G.ScanRay(200.0, 9.0)  # a doorway: too deep for a niche
    assert G.indentations(rays) == [90.0]


def test_hidden_room_rule():
    exits = [G.Exit(y, 30.0, 4.0, 9.0, 3) for y in (0.0, 180.0, -90.0)]
    # entered facing north (yaw 180): the walls to the left (east, -90) and right (west, 90)
    left_wall = wrap_degrees(180.0 + 90.0)
    assert G.hidden_room_sides(180.0, exits, [left_wall]) == []  # an exit already there
    exits2 = [G.Exit(y, 30.0, 4.0, 9.0, 3) for y in (0.0, 180.0, 45.0)]
    assert G.hidden_room_sides(180.0, exits2, [90.0]) == [90.0]
    # entered facing south or east: never hidden rooms
    assert G.hidden_room_sides(0.0, exits2, [90.0, -90.0]) == []
    assert G.hidden_room_sides(-90.0, exits2, [0.0, 180.0]) == []
    # only five-ways
    assert G.hidden_room_sides(180.0, exits2[:2], [90.0]) == []
    # no indentation on that side: the flush wall hides nothing
    assert G.hidden_room_sides(90.0, exits2, []) == []


# --- the End ---------------------------------------------------------------------------------------------------------


def test_ring_intersections():
    hits = G.ring_intersections(0.0, 0.0, 37.0, 42.0)
    assert hits == pytest.approx([42.0])
    out = G.ring_intersections(60.0, 0.0, 90.0, 42.0)  # outside, looking west through the ring
    assert out == pytest.approx([18.0, 102.0])
    assert G.ring_intersections(60.0, 0.0, 0.0, 42.0) == []


@pytest.mark.parametrize("horizontal,height", [(20.0, 5.0), (40.0, 15.0), (70.0, -3.0), (85.0, 10.0)])
def test_ballistic_pitch_hits_the_target_height(horizontal, height):
    speed, g, drag = 3.0, 0.05, 0.99
    p = G.ballistic_pitch(horizontal, height, speed, g, drag)
    assert p is not None
    h = G.simulate_shot(p, speed, g, drag, horizontal)
    assert h == pytest.approx(height, abs=0.05)
    # the flatter solution: aiming lower falls short
    assert G.simulate_shot(p + 1.0, speed, g, drag, horizontal) < height


def test_ballistic_pitch_out_of_range():
    assert G.ballistic_pitch(400.0, 0.0, 1.5, 0.03, 0.99) is None


def test_melee_stances_flank_the_head():
    head, body = Vec3(3.0, 65.0, 0.0), Vec3(0.0, 64.0, 0.0)
    a, b = G.melee_stances(head, body, side=2.0, back=1.0)
    for st in (a, b):
        assert st[0] == pytest.approx(2.0) and abs(st[1]) == pytest.approx(2.0)
    assert a[1] == pytest.approx(-b[1])


def test_ring_waypoint_is_inside_between_pillars():
    centres = [(42 * math.cos(math.radians(36 * i)), 42 * math.sin(math.radians(36 * i))) for i in range(10)]
    for start in ((100.0, 0.0), (-80.0, 30.0), (5.0, -90.0)):
        x, z = G.ring_waypoint(start[0], start[1], 42.0, pillar_count=10, fraction=0.75)
        assert math.hypot(x, z) == pytest.approx(31.5)
        assert min(math.hypot(x - cx, z - cz) for cx, cz in centres) > 8.0


def test_arc_waypoints_stay_on_the_circle_and_take_the_short_way():
    pts = G.arc_waypoints(170.0, -170.0, 36.0, step_deg=10.0)
    assert len(pts) == 2  # 20 degrees across the seam, not 340 the long way round
    for x, z in pts:
        assert math.hypot(x, z) == pytest.approx(36.0)
    assert G.angle_of(*pts[-1]) == pytest.approx(-170.0)
    assert G.arc_waypoints(0.0, 0.0, 10.0) == [pytest.approx((10.0, 0.0))]


def test_opposite_station_and_crystal_visibility():
    assert G.opposite_station_angle((42.0, 0.0)) == pytest.approx(180.0) or G.opposite_station_angle((42.0, 0.0)) == pytest.approx(-180.0)
    assert G.opposite_station_angle((0.0, 42.0)) == pytest.approx(-90.0)
    # a crystal 1.7 above a 5-block top, 40 blocks up: hidden from 20 away, seen from far
    assert not G.crystal_visible_from(20.0, 40.0, 5.0, 1.7)
    assert G.crystal_visible_from(130.0, 40.0, 5.0, 1.7)
    assert not G.crystal_visible_from(4.0, 0.0, 5.0, 1.7)


# --- cells -------------------------------------------------------------------------------------------------------------


def test_plan_cells_avoids_blocked_columns():
    blocked = {(1, 0), (1, 1), (1, -1)}
    path = plan_cells((0, 0), (2, 0), blocked=blocked)
    assert path is not None and path[-1] == (2, 0)
    assert not (set(path[:-1]) & blocked)
    steps = [(0, 0)] + path
    assert all(abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1 for a, b in zip(steps, steps[1:]))
    assert plan_cells((0, 0), (0, 0), blocked=set()) == []
    walled = {(x, z) for x in range(-5, 6) for z in range(-5, 6) if max(abs(x), abs(z)) == 2}
    assert plan_cells((0, 0), (4, 4), blocked=walled, bounds=(-5, -5, 5, 5)) is None


def test_standing_cell_counts_a_frame_top():
    assert standing_cell(Vec3(1.5, 24.8125, 2.5)) == BlockPos(1, 25, 2)  # on a 13/16 frame
    assert standing_cell(Vec3(1.5, 24.0, 2.5)) == BlockPos(1, 24, 2)
