"""Pure geometry: faces, headings, the player's footprint, rays and sweep peaks."""

import math

import pytest

from rsg.core.units import BlockPos, Facing, Vec3, facing_to
from rsg.motor.geometry import (
    BlockFace,
    Face,
    Heading,
    aim_candidates,
    body_cells,
    distance_to_block,
    facing_toward,
    feet_block,
    footprint_columns,
    hit_face,
    overhead_cells,
    parabolic_peak,
    ray_box,
    underfoot_cells,
    visible_faces,
)

W, H = 0.6, 1.8


def test_faces_and_adjacent_cells():
    b = BlockPos(3, 64, -2)
    assert BlockFace(b, Face.UP).adjacent == BlockPos(3, 65, -2)
    assert BlockFace(b, Face.WEST).adjacent == BlockPos(2, 64, -2)
    assert BlockFace(b, Face.SOUTH).adjacent == BlockPos(3, 64, -1)
    assert Face.NORTH.opposite is Face.SOUTH
    assert Face.parse("east") is Face.EAST
    c = BlockFace(b, Face.UP).center(inset=0.02)
    assert c == Vec3(3.5, 64.98, -1.5)


@pytest.mark.parametrize(
    "h, left",
    [(Heading.SOUTH, Heading.EAST), (Heading.WEST, Heading.SOUTH), (Heading.NORTH, Heading.WEST), (Heading.EAST, Heading.NORTH)],
)
def test_heading_left_hand_side(h, left):
    assert h.left is left
    assert h.right is left.opposite
    # the heading's yaw really points along (dx, dz)
    dx, dz = Facing(h.yaw, 0).horizontal_direction()
    assert (round(dx), round(dz)) == (h.dx, h.dz)


def test_heading_parse():
    assert Heading.parse("west") is Heading.WEST
    assert Heading.parse(91.0) is Heading.WEST
    assert Heading.parse(-179.0) is Heading.NORTH
    assert Heading.SOUTH.step(BlockPos(0, 70, 0), 2, dy=-1) == BlockPos(0, 69, 2)


def test_footprint_centered_and_straddling():
    assert footprint_columns(Vec3(0.5, 70, 0.5), W) == {(0, 0)}
    assert footprint_columns(Vec3(0.9, 70, 0.5), W) == {(0, 0), (1, 0)}
    assert footprint_columns(Vec3(0.95, 70, 0.95), W) == {(0, 0), (1, 0), (0, 1), (1, 1)}
    # touching an edge exactly is not an overlap
    assert footprint_columns(Vec3(0.7, 70, 0.5), W) == {(0, 0)}


def test_underfoot_and_overhead_cells():
    feet = Vec3(0.5, 70.0, 0.5)
    assert underfoot_cells(feet, W) == {BlockPos(0, 69, 0)}
    assert overhead_cells(feet, W, H) == {BlockPos(0, 72, 0)}
    assert body_cells(feet, W, H) == {BlockPos(0, 70, 0), BlockPos(0, 71, 0)}
    # mid-jump the block under the feet is still the carrying one
    assert BlockPos(0, 69, 0) in underfoot_cells(Vec3(0.5, 70.4, 0.5), W)
    # straddling two columns: both carry the player
    assert underfoot_cells(Vec3(0.95, 70.0, 0.5), W) == {BlockPos(0, 69, 0), BlockPos(1, 69, 0)}
    assert feet_block(Vec3(-0.2, 64.0, 3.999)) == BlockPos(-1, 64, 3)


def test_ray_box_reports_entry_face():
    lo, hi = Vec3(0, 0, 0), Vec3(1, 1, 1)
    assert ray_box(Vec3(0.5, 3, 0.5), Vec3(0, -1, 0), lo, hi) == pytest.approx((2.0, Face.UP))
    t, f = ray_box(Vec3(-2, 0.5, 0.5), Vec3(1, 0, 0), lo, hi)
    assert f is Face.WEST and t == pytest.approx(2.0)
    t, f = ray_box(Vec3(0.5, 0.5, 4), Vec3(0, 0, -1), lo, hi)
    assert f is Face.SOUTH
    assert ray_box(Vec3(0.5, 0.5, 0.5), Vec3(1, 0, 0), lo, hi) is None  # starts inside
    assert ray_box(Vec3(3, 3, 3), Vec3(1, 0, 0), lo, hi) is None  # misses


def test_hit_face_from_f3_facing():
    eye = Vec3(0.5, 71.62, 0.5)
    block = BlockPos(0, 69, 2)
    target = BlockFace(block, Face.UP).center(0.02)
    f = facing_to(eye, target)
    hit = hit_face(eye, f, block)
    assert hit is not None and hit[1] is Face.UP
    side = BlockFace(BlockPos(0, 70, 2), Face.NORTH).center(0.02)
    hit = hit_face(eye, facing_to(eye, side), BlockPos(0, 70, 2))
    assert hit is not None and hit[1] is Face.NORTH


def test_visible_faces_and_candidates():
    eye = Vec3(0.5, 71.62, 0.5)
    faces = set(visible_faces(eye, BlockPos(0, 70, 2)))
    assert faces == {Face.UP, Face.NORTH}
    cands = aim_candidates(eye, BlockPos(0, 70, 2))
    assert cands[0][0] in faces and len(cands) == 10
    # every candidate point lies on its face plane
    for f, p in cands:
        if f is Face.UP:
            assert p.y == pytest.approx(70.98)
        else:
            assert p.z == pytest.approx(2.02)


def test_distance_to_block():
    eye = Vec3(0.5, 71.62, 0.5)
    assert distance_to_block(eye, BlockPos(0, 70, 2)) == pytest.approx(math.hypot(1.5, 0.62))
    assert distance_to_block(eye, BlockPos(0, 71, 0)) == 0.0


def test_facing_toward_handles_straight_up_and_down():
    eye = Vec3(0.5, 71.62, 0.5)
    assert facing_toward(eye, Vec3(0.5, 73.0, 0.5), 37.0) == Facing(37.0, -90.0)
    assert facing_toward(eye, Vec3(0.5, 60.0, 0.5), -12.0) == Facing(-12.0, 90.0)
    assert facing_toward(eye, Vec3(-3.5, 71.62, 0.5)).yaw == pytest.approx(90.0)
    with pytest.raises(ValueError):
        facing_toward(eye, eye)


def test_parabolic_peak_refines_and_handles_plateaus():
    xs = [0, 10, 20, 30, 40]
    ys = [1, 4, 9, 4, 1]
    x, y = parabolic_peak(xs, ys)
    assert x == pytest.approx(20.0) and y == pytest.approx(9.0)
    x, _ = parabolic_peak(xs, [1, 6, 9, 2, 1])
    assert 10.0 < x < 20.0  # pulled toward the larger neighbour
    x, y = parabolic_peak(xs, [1, 5, 5, 5, 1])
    assert x == pytest.approx(20.0) and y == 5
    assert parabolic_peak(xs, [None] * 5) is None
    assert parabolic_peak(xs, [None, 3, None, None, None]) == (10, 3.0)
