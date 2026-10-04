import math

import pytest

from rsg.core.units import (
    BlockPos,
    Cardinal,
    ChunkPos,
    Dimension,
    Facing,
    Vec3,
    cardinal_from_yaw,
    chunk_coord,
    chunk_offset,
    convert_position,
    facing_from_mineflayer,
    facing_to,
    facing_to_mineflayer,
    nether_to_overworld,
    overworld_to_nether,
    pitch_to,
    wrap_degrees,
    yaw_delta,
    yaw_to,
)

# Known F3 <-> Mineflayer pairs (F3 yaw deg, F3 pitch deg) <-> (mineflayer yaw rad, pitch rad).
PAIRS = [
    ((0.0, 0.0), (math.pi, 0.0)),  # south
    ((90.0, 0.0), (math.pi / 2, 0.0)),  # west
    ((180.0, 0.0), (0.0, 0.0)),  # north
    ((-90.0, 0.0), (3 * math.pi / 2, 0.0)),  # east
    ((45.0, 30.0), (3 * math.pi / 4, -math.radians(30.0))),  # south-west, looking down 30
    ((0.0, -90.0), (math.pi, math.pi / 2)),  # straight up
]


@pytest.mark.parametrize("f3,mf", PAIRS)
def test_mineflayer_round_trip(f3, mf):
    f = facing_from_mineflayer(*mf)
    assert f.yaw == pytest.approx(wrap_degrees(f3[0]), abs=1e-9)
    assert f.pitch == pytest.approx(f3[1], abs=1e-9)
    yaw_mf, pitch_mf = facing_to_mineflayer(Facing(*f3))
    assert math.isclose((yaw_mf - mf[0] + math.pi) % (2 * math.pi) - math.pi, 0.0, abs_tol=1e-9)
    assert pitch_mf == pytest.approx(mf[1], abs=1e-9)


def test_direction_vectors_follow_f3_convention():
    def d(yaw, pitch=0.0):
        v = Facing(yaw, pitch).direction()
        return round(v.x, 6), round(v.y, 6), round(v.z, 6)

    assert d(0) == (0.0, 0.0, 1.0)  # south = +Z
    assert d(90) == (-1.0, 0.0, 0.0)  # west = -X
    assert d(180) == (0.0, 0.0, -1.0)  # north = -Z
    assert d(-90) == (1.0, 0.0, 0.0)  # east = +X
    assert d(0, 90)[1] == -1.0  # pitch +90 = straight down


def test_cardinals_match_f3_rounding():
    assert cardinal_from_yaw(0) is Cardinal.SOUTH
    assert cardinal_from_yaw(44.9) is Cardinal.SOUTH
    assert cardinal_from_yaw(45) is Cardinal.WEST
    assert cardinal_from_yaw(180) is Cardinal.NORTH
    assert cardinal_from_yaw(-180) is Cardinal.NORTH
    assert cardinal_from_yaw(-90) is Cardinal.EAST


def test_wrap_and_delta():
    assert wrap_degrees(190) == -170
    assert wrap_degrees(-180) == 180
    assert wrap_degrees(540) == 180
    assert yaw_delta(170, -170) == pytest.approx(20)
    assert yaw_delta(-170, 170) == pytest.approx(-20)
    f = Facing(370, 120)
    assert f.yaw == 10 and f.pitch == 90


def test_yaw_pitch_to_target():
    o = Vec3(0, 64, 0)
    assert yaw_to(o, Vec3(0, 64, 10)) == pytest.approx(0)
    assert yaw_to(o, Vec3(-10, 64, 0)) == pytest.approx(90)
    assert yaw_to(o, Vec3(10, 64, 0)) == pytest.approx(-90)
    assert pitch_to(o, Vec3(0, 54, 10)) == pytest.approx(45)
    f = facing_to(o, Vec3(3, 70, -4))
    v = f.direction()
    assert v.x == pytest.approx(3 / math.sqrt(9 + 36 + 16), abs=1e-9)


def test_chunks_and_negative_coordinates():
    assert chunk_coord(-0.5) == -1 and chunk_offset(-0.5) == 15
    assert chunk_coord(15.99) == 0 and chunk_offset(15.99) == 15
    assert Vec3(-17.2, 64, 33.9).chunk_relative() == (14, 1)
    assert Vec3(-17.2, 64, 33.9).chunk() == ChunkPos(-2, 2)
    assert ChunkPos(3, -2).relative_block(8, 8) == (56, -24)
    e = ChunkPos(3, -2).eye_target()
    assert (e.x, e.z) == (56.0, -24.0)
    assert BlockPos(-1, 5, 16).chunk() == ChunkPos(-1, 1)
    with pytest.raises(ValueError):
        BlockPos(1.5, 2, 3)


def test_nether_scaling():
    ow = Vec3(800, 70, -1600)
    n = overworld_to_nether(ow)
    assert (n.x, n.y, n.z) == (100, 70, -200)
    assert nether_to_overworld(n) == ow
    assert convert_position(ow, Dimension.OVERWORLD, Dimension.OVERWORLD) is ow
    with pytest.raises(ValueError):
        convert_position(ow, Dimension.OVERWORLD, Dimension.END)


def test_report_triangulation_formula_consistent_with_convention():
    """s = ((x2-x1)cos t2 + (z2-z1) sin t2)/sin(t2-t1); target = (x1 - s sin t1, z1 + s cos t1)."""
    target = Vec3(1000.0, 0, 1500.0)
    p1, p2 = Vec3(0, 0, 0), Vec3(300, 0, -50)
    t1, t2 = math.radians(yaw_to(p1, target)), math.radians(yaw_to(p2, target))
    s = ((p2.x - p1.x) * math.cos(t2) + (p2.z - p1.z) * math.sin(t2)) / math.sin(t2 - t1)
    x, z = p1.x - s * math.sin(t1), p1.z + s * math.cos(t1)
    assert x == pytest.approx(target.x, abs=1e-6) and z == pytest.approx(target.z, abs=1e-6)
