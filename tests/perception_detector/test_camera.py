"""Bearing math: perspective projection with a vertical FOV, at FOV 70 and 30."""

import math

import pytest

from rsg.core.units import Facing, Vec3, facing_to, wrap_degrees, yaw_delta
from rsg.perception.detector.camera import AABB, CameraModel, direction_angles


@pytest.mark.parametrize("fov", [70.0, 30.0])
def test_intrinsics(fov: float) -> None:
    cam = CameraModel(1280, 720, fov)
    assert cam.focal_px == pytest.approx(360.0 / math.tan(math.radians(fov / 2)))
    # the top edge of the frame is exactly half the vertical FOV above the crosshair
    off = cam.pixel_to_offsets(cam.cx, 0.0, Facing(0.0, 0.0))
    assert off.pitch_offset_deg == pytest.approx(-fov / 2, abs=1e-9)
    # horizontal FOV follows the aspect ratio
    assert cam.hfov_deg == pytest.approx(math.degrees(2 * math.atan(640 / cam.focal_px)))
    assert cam.hfov_deg > fov


def test_crosshair_is_the_frame_centre(cam70: CameraModel) -> None:
    off = cam70.pixel_to_offsets(640.0, 360.0, Facing(37.0, 12.0))
    assert off.yaw_offset_deg == pytest.approx(0.0, abs=1e-9)
    assert off.pitch_offset_deg == pytest.approx(0.0, abs=1e-9)
    assert off.world_yaw == pytest.approx(37.0)
    assert off.world_pitch == pytest.approx(12.0)
    assert not off.assumed_level


def test_sign_conventions(cam70: CameraModel) -> None:
    right = cam70.pixel_to_offsets(900.0, 360.0, Facing(0.0, 0.0))
    below = cam70.pixel_to_offsets(640.0, 500.0, Facing(0.0, 0.0))
    assert right.yaw_offset_deg > 0  # right of the crosshair = clockwise
    assert below.pitch_offset_deg > 0  # below the crosshair = positive pitch
    # facing south (yaw 0), the right-hand side is west (-X)
    d = cam70.ray(900.0, 360.0, Facing(0.0, 0.0))
    assert d[0] < 0


@pytest.mark.parametrize("fov", [70.0, 30.0])
@pytest.mark.parametrize("cam_facing", [Facing(0.0, 0.0), Facing(-135.0, 25.0), Facing(170.0, -40.0), Facing(60.0, 80.0)])
def test_world_point_round_trip(fov: float, cam_facing: Facing) -> None:
    """Project world points, read the pixel back: the bearing matches units.facing_to exactly."""
    cam = CameraModel(1280, 720, fov)
    eye = Vec3(10.5, 70.62, -3.25)
    span = math.tan(math.radians(fov / 2)) * 0.9
    for fx, fy in [(0.0, 0.0), (0.7, 0.0), (-0.9, 0.5), (0.4, -0.8), (-0.3, -0.3)]:
        fwd = cam_facing.direction()
        y = math.radians(cam_facing.yaw)
        right = Vec3(-math.cos(y), 0.0, -math.sin(y))
        # a point in front of the camera, off-axis by (fx, fy) of the half-FOV
        up = Vec3(right.y * fwd.z - right.z * fwd.y, right.z * fwd.x - right.x * fwd.z, right.x * fwd.y - right.y * fwd.x)
        p = eye + fwd.scale(25.0) + right.scale(25.0 * span * fx * 1280 / 720) - up.scale(25.0 * span * fy)
        proj = cam.project_point(eye, cam_facing, p)
        assert proj is not None
        u, v, depth = proj
        off = cam.pixel_to_offsets(u, v, cam_facing)
        truth = facing_to(eye, p)
        assert off.world_yaw == pytest.approx(truth.yaw, abs=1e-6) or abs(yaw_delta(off.world_yaw, truth.yaw)) < 1e-6
        assert off.world_pitch == pytest.approx(truth.pitch, abs=1e-6)
        assert off.yaw_offset_deg == pytest.approx(yaw_delta(cam_facing.yaw, truth.yaw), abs=1e-6)
        assert off.pitch_offset_deg == pytest.approx(truth.pitch - cam_facing.pitch, abs=1e-6)


@pytest.mark.parametrize("fov", [70.0, 30.0])
def test_offsets_to_pixel_inverse(fov: float) -> None:
    cam = CameraModel(1280, 720, fov)
    for pitch in (-30.0, 0.0, 20.0):
        for yo, po in [(0.0, 0.0), (5.0, -3.0), (-10.0, 8.0)]:
            if abs(yo) > cam.hfov_deg / 2 or abs(po) > fov / 2:
                continue
            px = cam.offsets_to_pixel(yo, po, pitch=pitch)
            assert px is not None
            back = cam.pixel_to_offsets(px[0], px[1], pitch=pitch)
            assert back.yaw_offset_deg == pytest.approx(yo, abs=1e-6)
            assert back.pitch_offset_deg == pytest.approx(po, abs=1e-6)


def test_level_assumption_is_flagged_and_exact_at_level(cam30: CameraModel) -> None:
    off = cam30.pixel_to_offsets(800.0, 300.0)
    assert off.assumed_level and off.world_yaw is None and off.world_pitch is None
    exact = cam30.pixel_to_offsets(800.0, 300.0, Facing(0.0, 0.0))
    assert off.yaw_offset_deg == pytest.approx(exact.yaw_offset_deg)
    # at level, yaw offset is atan(x / f) exactly
    assert off.yaw_offset_deg == pytest.approx(math.degrees(math.atan(160.0 / cam30.focal_px)))


def test_fov30_resolves_finer_than_fov70(cam70: CameraModel, cam30: CameraModel) -> None:
    assert cam30.pixel_angle_deg() < cam70.pixel_angle_deg() / 2
    # roughly 0.1 degree per pixel at FOV 70 on a 720-pixel-high frame
    assert 0.08 < cam70.pixel_angle_deg() < 0.12


def test_behind_camera_is_none(cam70: CameraModel) -> None:
    eye = Vec3(0.0, 64.0, 0.0)
    assert cam70.project_point(eye, Facing(0.0, 0.0), Vec3(0.0, 64.0, -5.0)) is None
    assert cam70.offsets_to_pixel(179.0, 0.0) is None


def test_project_aabb_and_truncation(cam70: CameraModel) -> None:
    eye = Vec3(0.0, 65.62, 0.0)
    f = Facing(0.0, 0.0)
    box = AABB.entity(Vec3(0.0, 64.0, 10.0), 0.6, 1.8)
    res = cam70.project_aabb(eye, f, box)
    assert res is not None
    (x0, y0, x1, y1), trunc = res
    assert not trunc and x0 < 640 < x1 and y0 < 360 < y1
    # a box straddling the camera is cut by the near plane
    big = AABB(Vec3(-1.0, 64.0, -1.0), Vec3(1.0, 66.0, 3.0))
    res2 = cam70.project_aabb(eye, f, big)
    assert res2 is not None and res2[1]
    # a box fully behind is not visible
    assert cam70.project_aabb(eye, f, AABB.entity(Vec3(0.0, 64.0, -10.0), 0.6, 1.8)) is None


@pytest.mark.parametrize("fov", [70.0, 30.0])
@pytest.mark.parametrize("cam_pitch", [0.0, 15.0, -20.0])
def test_distance_from_vertical_extent_is_exact_for_a_segment(fov: float, cam_pitch: float) -> None:
    cam = CameraModel(1280, 720, fov)
    eye = Vec3(0.0, 65.62, 0.0)
    facing = Facing(0.0, cam_pitch)
    for dist in (6.0, 15.0, 40.0):
        base_y = 64.0 + dist * -math.tan(math.radians(cam_pitch))  # keep the segment in view
        top = cam.project_point(eye, facing, Vec3(0.0, base_y + 2.9, dist))
        bot = cam.project_point(eye, facing, Vec3(0.0, base_y, dist))
        if top is None or bot is None or not (0 <= top[1] < 720 and 0 <= bot[1] < 720):
            continue
        d = cam.distance_from_vertical_extent(top[0], top[1], bot[1], 2.9, facing)
        assert d == pytest.approx(dist, rel=1e-6)


def test_ground_distance_and_point(cam70: CameraModel) -> None:
    eye = Vec3(5.0, 65.62, 5.0)
    facing = Facing(90.0, 30.0)  # west, looking down
    target = Vec3(-3.0, 64.0, 5.0)  # 8 blocks west on the floor, 1.62 below the eye
    p = cam70.project_point(eye, facing, target)
    assert p is not None
    d = cam70.ground_distance(p[0], p[1], facing, 1.62)
    assert d == pytest.approx(8.0, rel=1e-6)
    gp = cam70.ground_point(eye, p[0], p[1], facing, 1.62)
    assert gp is not None and gp.distance(target) < 1e-6
    # rays at or above the horizon never meet the ground; unknown pitch gives None
    assert cam70.ground_distance(640.0, 0.0, Facing(0.0, 0.0), 1.62) is None
    assert cam70.ground_distance(p[0], p[1], None, 1.62) is None


def test_direction_angles_matches_units() -> None:
    for yaw, pitch in [(0.0, 0.0), (90.0, 10.0), (-45.0, -60.0), (180.0, 5.0)]:
        d = Facing(yaw, pitch).direction()
        y, p = direction_angles(d.x, d.y, d.z)
        assert abs(wrap_degrees(y - yaw)) < 1e-9 and p == pytest.approx(pitch)


def test_invalid_camera() -> None:
    with pytest.raises(ValueError):
        CameraModel(0, 720, 70.0)
    with pytest.raises(ValueError):
        CameraModel(1280, 720, 0.5)
    with pytest.raises(ValueError):
        AABB(Vec3(1, 1, 1), Vec3(0, 0, 0))
