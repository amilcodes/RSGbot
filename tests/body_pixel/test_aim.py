"""Aim math (perspective from FOV and resolution), counts, the gain store, calibration."""

import math

import pytest

from rsg.core.config import ClientSettingsProfile
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import Fact, FactBase, FactStatus
from rsg.core.units import Facing, wrap_degrees
from rsg.bodies.pixel.aim import (
    FACT_SENSITIVITY_CURVE,
    FACT_TURN_DEGREES,
    AimCalibrationError,
    AimGain,
    AimGainStore,
    AimSample,
    CountAccumulator,
    calibrate_aim_gain,
    fit_gain,
    gain_from_facts,
    look_deltas,
    require_gain,
    screen_aim_deltas,
)
from rsg.perception.detector.camera import CameraModel

SIZE = (1280, 720)


def test_crosshair_pixel_needs_no_turn():
    d = screen_aim_deltas(640, 360, SIZE, 70.0, 0.0)
    assert d.dyaw_deg == pytest.approx(0.0, abs=1e-9) and d.dpitch_deg == pytest.approx(0.0, abs=1e-9)


def test_vertical_fov_edges_map_to_half_the_fov():
    top = screen_aim_deltas(640, 0, SIZE, 70.0, 0.0)
    assert top.dpitch_deg == pytest.approx(-35.0, abs=1e-6)  # up is negative pitch
    bottom = screen_aim_deltas(640, 720, SIZE, 70.0, 0.0)
    assert bottom.dpitch_deg == pytest.approx(35.0, abs=1e-6)
    hfov = CameraModel(*SIZE, 70.0).hfov_deg
    right = screen_aim_deltas(1280, 360, SIZE, 70.0, 0.0)
    assert right.dyaw_deg == pytest.approx(hfov / 2, abs=1e-6)
    narrow = screen_aim_deltas(640, 0, SIZE, 30.0, 0.0)  # the FOV-30 eye alignment profile
    assert narrow.dpitch_deg == pytest.approx(-15.0, abs=1e-6)


def test_aim_deltas_put_the_target_ray_on_the_crosshair():
    cam = CameraModel(*SIZE, 70.0)
    for pitch in (-40.0, 0.0, 25.0):
        start = Facing(30.0, pitch)
        u, v = 1000.0, 200.0
        ray = cam.ray(u, v, start)
        d = screen_aim_deltas(u, v, SIZE, 70.0, pitch)
        new = Facing(wrap_degrees(start.yaw + d.dyaw_deg), start.pitch + d.dpitch_deg)
        fwd = new.direction()
        assert fwd.x == pytest.approx(ray[0], abs=1e-9) and fwd.y == pytest.approx(ray[1], abs=1e-9) and fwd.z == pytest.approx(ray[2], abs=1e-9)
        assert not d.assumed_level


def test_unknown_pitch_assumes_level_and_says_so():
    d = screen_aim_deltas(1000, 200, SIZE, 70.0, None)
    assert d.assumed_level and d.target_pitch is None


def test_a_pixel_beyond_the_zenith_is_reached_by_turning_around():
    # looking up at -80 with FOV 70, the top-centre ray points 115 degrees up: behind, at pitch -65
    d = screen_aim_deltas(640, 0, SIZE, 70.0, -80.0)
    assert abs(d.dyaw_deg) == pytest.approx(180.0) and d.target_pitch == pytest.approx(-65.0)
    assert not d.clamped and -90.0 <= d.target_pitch <= 90.0


def test_look_deltas_turn_the_short_way():
    d = look_deltas(Facing(170.0, 0.0), -170.0, 10.0)
    assert d.dyaw_deg == pytest.approx(20.0) and d.dpitch_deg == pytest.approx(10.0)
    d = look_deltas(Facing(-170.0, 50.0), 170.0, 120.0)
    assert d.dyaw_deg == pytest.approx(-20.0) and d.target_pitch == 90.0 and d.clamped


def test_count_accumulator_carries_fractions():
    acc = CountAccumulator()
    sent = [acc.take(0.4, -0.4) for _ in range(5)]
    assert sum(s[0] for s in sent) == 2 and sum(s[1] for s in sent) == -2
    assert abs(acc.rx) < 1 and abs(acc.ry) < 1


def test_gain_converts_both_ways():
    g = AimGain(counts_per_degree_yaw=8.0, counts_per_degree_pitch=10.0, source="calibrated")
    assert g.counts(1.5, -2.0) == (12.0, -20.0)
    assert g.degrees(12.0, -20.0) == (1.5, -2.0)
    assert not g.provisional


def test_gain_store_round_trip(tmp_path):
    prof = ClientSettingsProfile()
    store = AimGainStore(tmp_path, "m1")
    assert store.load(prof) is None
    store.save(AimGain(counts_per_degree_yaw=6.0, counts_per_degree_pitch=6.5, source="calibrated"), prof)
    g = store.load(prof)
    assert g is not None and g.counts_per_degree_pitch == 6.5 and g.profile_key == prof.calibration_key()
    other = ClientSettingsProfile(fov_normal=80)
    assert store.load(other) is None  # keyed by the client profile


def _mouse_facts(turn: float = 0.15) -> FactBase:
    common = {"version": "1.16.1", "source_url": "https://example.org/mouse", "status": FactStatus.CALCULATED}
    return FactBase(
        [
            Fact(id=FACT_TURN_DEGREES, title="t", value=turn, **common),
            Fact(id=FACT_SENSITIVITY_CURVE, title="c", value={"scale": 0.6, "offset": 0.2, "power": 3, "multiplier": 8.0}, **common),
        ]
    )


def test_gain_from_facts_only_when_the_facts_exist():
    assert gain_from_facts(FactBase.load_core(), 0.5) is None  # not in core facts yet (core change request)
    assert gain_from_facts(_mouse_facts(), None) is None
    g = gain_from_facts(_mouse_facts(), 0.5)
    assert g is not None and g.provisional
    # sensitivity 100% (0.5): f = 0.5; unit = f^3 * 8 = 1.0; 0.15 deg per count
    assert g.counts_per_degree_yaw == pytest.approx(1 / 0.15)


def test_require_gain_fails_closed():
    with pytest.raises(NotConfigured):
        require_gain(None)


def test_fit_gain_and_linearity():
    s = [AimSample("yaw", 100, 12.0), AimSample("yaw", 200, 24.0), AimSample("pitch", 100, 10.0), AimSample("pitch", 50, 5.0)]
    g = fit_gain(s, max_residual_deg=0.1)
    assert g.counts_per_degree_yaw == pytest.approx(100 / 12) and g.counts_per_degree_pitch == pytest.approx(10.0)
    accel = [AimSample("yaw", 100, 10.0), AimSample("yaw", 400, 80.0), AimSample("pitch", 100, 10.0), AimSample("pitch", 50, 5.0)]
    with pytest.raises(AimCalibrationError):
        fit_gain(accel, max_residual_deg=0.3)
    with pytest.raises(AimCalibrationError):
        fit_gain(s[:1], max_residual_deg=1)


class Cam:
    """Simulated camera: counts turn it; reads are quantised like F3 (0.1 degree)."""

    def __init__(self, dpc_yaw: float, dpc_pitch: float, pitch: float = 0.0, accel: float = 0.0) -> None:
        self.yaw, self.pitch = 170.0, pitch
        self.dy, self.dp, self.accel = dpc_yaw, dpc_pitch, accel
        self.readable = True

    async def turn(self, dx: int, dy: int) -> None:
        k = 1.0 + self.accel * abs(dx) / 100.0
        self.yaw = wrap_degrees(self.yaw + dx * self.dy * k)
        self.pitch = max(-90.0, min(90.0, self.pitch + dy * self.dp))

    async def read(self) -> Facing | None:
        if not self.readable:
            return None
        return Facing(round(self.yaw, 1), round(self.pitch, 1))


async def test_calibration_recovers_the_gain_through_quantised_f3_reads():
    cam = Cam(0.12, 0.09, pitch=20.0)
    g = await calibrate_aim_gain(cam.turn, cam.read, profile_key="k")
    assert g.counts_per_degree_yaw == pytest.approx(1 / 0.12, rel=0.01)
    assert g.counts_per_degree_pitch == pytest.approx(1 / 0.09, rel=0.01)
    assert g.source == "calibrated" and g.profile_key == "k" and g.samples == 6
    assert abs(cam.pitch) < 89  # the pitch sweep stayed clear of the clamp


async def test_calibration_rejects_acceleration_and_unreadable_f3():
    with pytest.raises(AimCalibrationError):
        await calibrate_aim_gain(Cam(0.12, 0.09, accel=0.5).turn, Cam(0.12, 0.09, accel=0.5).read)
    cam = Cam(0.12, 0.09, accel=0.5)
    with pytest.raises(AimCalibrationError):
        await calibrate_aim_gain(cam.turn, cam.read)
    dark = Cam(0.1, 0.1)
    dark.readable = False
    with pytest.raises(AimCalibrationError):
        await calibrate_aim_gain(dark.turn, dark.read)


def test_degrees_math_sanity():
    # one pixel at the crosshair subtends atan(1/f) degrees
    cam = CameraModel(*SIZE, 70.0)
    d = screen_aim_deltas(641, 360, SIZE, 70.0, 0.0)
    assert d.dyaw_deg == pytest.approx(math.degrees(math.atan(1 / cam.focal_px)), rel=1e-6)
