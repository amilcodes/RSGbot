"""Unit conversion at the StateBody boundary and the client camera model."""

import math

import pytest

from rsg.core.units import Facing, Vec3, facing_from_mineflayer, facing_to_mineflayer
from rsg.bodies.state.convert import half_up
from rsg.bodies.state.projection import CameraModel, angular_offsets, basis, pixel_to_facing, project, project_box, box_corners

PAIRS = [
    # (mineflayer yaw rad, mineflayer pitch rad) -> (F3 yaw deg, F3 pitch deg)
    ((0.0, 0.0), (180.0, 0.0)),  # Mineflayer 0 = north = F3 180
    ((math.pi, 0.0), (0.0, 0.0)),  # south
    ((math.pi / 2, 0.0), (90.0, 0.0)),  # west
    ((3 * math.pi / 2, 0.0), (-90.0, 0.0)),  # east
    ((math.pi, math.pi / 4), (0.0, -45.0)),  # looking up is negative F3 pitch
    ((math.pi, -math.pi / 2), (0.0, 90.0)),  # straight down
]


@pytest.mark.parametrize(("mf", "f3"), PAIRS)
def test_mineflayer_pairs(mf, f3):
    f = facing_from_mineflayer(*mf)
    assert math.cos(math.radians(f.yaw - f3[0])) == pytest.approx(1.0, abs=1e-12)  # same heading (180 == -180)
    assert f.pitch == pytest.approx(f3[1], abs=1e-9)
    back = facing_to_mineflayer(Facing(*f3))
    assert math.cos(back[0] - mf[0]) == pytest.approx(1.0) and back[1] == pytest.approx(mf[1])


def test_round_trip_many_angles():
    for yaw in range(-179, 181, 7):
        for pitch in range(-90, 91, 15):
            f = Facing(float(yaw), float(pitch))
            g = facing_from_mineflayer(*facing_to_mineflayer(f))
            assert g.yaw == pytest.approx(f.yaw, abs=1e-9) and g.pitch == pytest.approx(f.pitch, abs=1e-9)


def test_half_up_matches_java_format():
    assert half_up(0.0005, 3) == 0.001
    assert half_up(-0.0005, 3) == -0.001
    assert half_up(2.5, 0) == 3.0  # Python round() would give 2
    assert half_up(12.34565, 4) == 12.3457
    assert half_up(-179.95, 1) == -180.0


CAM = CameraModel(70.0, 1280, 720)


def test_basis_right_hand_is_west_when_facing_south():
    b = basis(Facing(0.0, 0.0))
    assert b.forward == pytest.approx((0.0, 0.0, 1.0), abs=1e-12)
    assert b.right == pytest.approx((-1.0, 0.0, 0.0), abs=1e-12)
    assert b.up == pytest.approx((0.0, 1.0, 0.0), abs=1e-12)


def test_projection_centre_edges_and_behind():
    eye, f = Vec3(0, 0, 0), Facing(0.0, 0.0)
    assert project(CAM, eye, f, Vec3(0, 0, 10)) == pytest.approx((640.0, 360.0))
    ty = math.tan(math.radians(35))
    assert project(CAM, eye, f, Vec3(0, 10 * ty, 10)) == pytest.approx((640.0, 0.0))
    tx = ty * CAM.aspect
    assert project(CAM, eye, f, Vec3(-10 * tx, 0, 10)) == pytest.approx((1280.0, 360.0))  # west = right
    assert project(CAM, eye, f, Vec3(0, 0, -5)) is None
    assert CAM.horizontal_fov_deg == pytest.approx(102.45, abs=0.05)


def test_angular_offsets_signs():
    eye, f = Vec3(0, 0, 0), Facing(0.0, 0.0)
    yaw_off, pitch_off = angular_offsets(eye, f, Vec3(-1, -1, 10))
    assert yaw_off > 0 and pitch_off > 0  # right of and below the crosshair


def test_pixel_to_facing_inverts_projection():
    eye = Vec3(3.0, 70.0, -4.0)
    for facing in (Facing(0, 0), Facing(123.0, -20.0), Facing(-60.0, 40.0)):
        for target in (Vec3(10, 68, 5), Vec3(-2, 75, -20), Vec3(3.5, 69, 1)):
            px = project(CAM, eye, facing, target)
            if px is None:
                continue
            aimed = pixel_to_facing(CAM, facing, *px)
            assert project(CAM, eye, aimed, target) == pytest.approx((640.0, 360.0), abs=1e-6)


def test_project_box_clips_to_the_frame():
    eye, f = Vec3(0, 0, 0), Facing(0.0, 0.0)
    bb = project_box(CAM, eye, f, box_corners(-0.3, -1, 4.7, 0.3, 0.95, 5.3))
    assert bb is not None and 0 <= bb[0] < 640 < bb[2] <= 1280 and 0 <= bb[1] < 360 < bb[3] <= 720
    assert project_box(CAM, eye, f, box_corners(-0.3, 0, -5.3, 0.3, 1, -4.7)) is None
