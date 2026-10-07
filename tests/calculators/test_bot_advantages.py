"""Bot advantages (docs/BOT_ADVANTAGES.md): yaw ledger, sub-pixel eye, precise triangulation,
F3+C parsing, arrow ballistics, pie-ray geometry. All synthetic: no game, no jar."""

from __future__ import annotations

import asyncio
import math

import numpy as np
import pytest

from rsg.calculators.ballistics import (
    AimUncertainty,
    best_aim,
    centre_pitch,
    crystal_box,
    fly,
    hit_probability,
    launch_direction,
    mc_cos,
    mc_sin,
    snap_crystal_y,
)
from rsg.calculators.eye_subpixel import SpriteTemplate, bearing_of_pixel, disc_template, register_sprite, render_sprite_mask
from rsg.calculators.f3c import parse_f3c
from rsg.calculators.pie_ray import EdgeObservation, bisect_edge, hfov_deg, locate_section, transitions, visible_interval
from rsg.calculators.precise_eye import CameraCalibration, error_budget, simulate_campaign
from rsg.calculators.yaw_ledger import (
    LATTICE_SENSITIVITY,
    AxisLedger,
    java_fixed,
    lattice_quantum,
    lattice_report,
    mc_wrap_degrees_f32,
    turn_step_deg,
)
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.camera import CameraModel

Q = 1.0 / 64.0


# --- a tiny model of the client's yaw (float32 accumulation, Java %.1f / %.2f) ----------------------------


class GameYaw:
    def __init__(self, start_index: int, step: float) -> None:
        self.yaw = np.float32(start_index * Q)
        self.step = step

    def turn(self, counts: int) -> None:
        self.yaw = np.float32(float(self.yaw) + counts * self.step)

    def f3(self) -> str:
        return java_fixed(mc_wrap_degrees_f32(float(self.yaw)), 1)

    def f3c(self) -> str:
        return java_fixed(float(self.yaw), 2)


# --- yaw ledger ----------------------------------------------------------------------------------------------


def test_lattice_sensitivity_is_a_64th_of_a_degree() -> None:
    assert lattice_quantum(LATTICE_SENSITIVITY) == Q
    assert abs(turn_step_deg(LATTICE_SENSITIVITY) - Q) < 1e-9
    assert lattice_quantum(0.5) is None  # 0.15000001 degree per count: no exact grid
    assert abs(turn_step_deg(0.5) - 0.15) < 1e-6  # matches the calibrated 6.6666666651 counts/degree
    rep = lattice_report(LATTICE_SENSITIVITY, walk_steps=5000)
    assert rep.counts_per_turn == 23040
    assert rep.simulated_max_offgrid_deg is not None and rep.simulated_max_offgrid_deg < 1e-6


def test_java_formatting_half_up() -> None:
    assert java_fixed(0.25, 1) == "0.3"
    assert java_fixed(-0.25, 1) == "-0.3"
    assert java_fixed(0.125, 2) == "0.13"
    assert java_fixed(12.34375, 1) == "12.3"
    assert mc_wrap_degrees_f32(180.0) == -180.0
    assert mc_wrap_degrees_f32(-540.25) == 179.75


@pytest.mark.parametrize("seed", range(4))
def test_ledger_cold_start_becomes_exact_from_f3_alone(seed: int) -> None:
    rng = np.random.default_rng(seed)
    step = turn_step_deg(LATTICE_SENSITIVITY)
    worst_reads = 0
    for _ in range(60):
        truth = int(rng.integers(-40000, 40000))
        game = GameYaw(truth, step)
        led = AxisLedger(Q)
        led.observe_f3(game.f3())
        reads = 1
        while not led.exact:
            plan = led.plan_probe()
            assert plan.counts != 0, "no splitting probe found"
            game.turn(plan.counts)
            led.turn(plan.counts)
            led.observe_f3(game.f3())
            reads += 1
            assert reads < 10
        worst_reads = max(worst_reads, reads)
        assert led.value_deg() == pytest.approx(mc_wrap_degrees_f32(float(game.yaw)), abs=1e-9)
        # long batched turns keep it exact
        for c in rng.integers(-3000, 3000, size=20):
            game.turn(int(c))
            led.turn(int(c))
        assert led.value_deg() == pytest.approx(mc_wrap_degrees_f32(float(game.yaw)), abs=1e-6)
        assert led.observe_f3(game.f3()) == 1  # still consistent with the game's own text
    assert worst_reads <= 6


def test_ledger_f3c_anchors_in_one_read_and_relock_widens() -> None:
    step = turn_step_deg(LATTICE_SENSITIVITY)
    game = GameYaw(123457, step)  # unwrapped yaw 1929 degrees
    led = AxisLedger(Q)
    led.observe_f3c(game.f3c())
    assert led.exact and led.float_safe() is True
    led.relock()  # a screen re-locked the cursor: +-1 count
    assert led.size == 3
    while not led.exact:
        plan = led.plan_probe()
        game.turn(plan.counts)
        led.turn(plan.counts)
        led.observe_f3(game.f3())
    assert led.value_deg() == pytest.approx(mc_wrap_degrees_f32(float(game.yaw)), abs=1e-9)


def test_ledger_flags_an_inconsistent_reading() -> None:
    led = AxisLedger(Q)
    led.observe_f3("10.0")
    led.observe_f3("50.0")  # impossible without a turn
    assert led.inconsistent and led.spread_deg() == math.inf


def test_pitch_ledger_slam_is_exact() -> None:
    led = AxisLedger(Q, axis="pitch")
    led.observe_f3("12.3")
    led.turn(led.slam(+1))
    assert led.exact and led.value_deg() == 90.0
    led.turn(-90 * 64)
    assert led.value_deg() == 0.0


# --- sub-pixel eye ------------------------------------------------------------------------------------------


def _scene(rng: np.random.Generator, cam: CameraModel, tpl: SpriteTemplate, *, occlude: bool = False):
    yaw = round(rng.uniform(-180, 180) / Q) * Q
    pitch = round(rng.uniform(-30, 5) / Q) * Q
    cp = Vec3(10.3, 71.62, -20.7)
    b = yaw + rng.uniform(-1.0, 1.0)
    h = rng.uniform(5, 12)
    el = -pitch + rng.uniform(-3, 3)
    e = Vec3(cp.x - h * math.sin(math.radians(b)), cp.y + h * math.tan(math.radians(el)), cp.z + h * math.cos(math.radians(b)))
    mask, origin = render_sprite_mask(cam, cp, Facing(yaw, pitch), e, tpl)
    if occlude:
        hh, ww = mask.shape
        s = ww // 8
        mask[hh // 3 : hh // 3 + s, ww // 2 : ww // 2 + s] = 0.0
    true_b = math.degrees(math.atan2(-(e.x - cp.x), e.z - cp.z))
    return mask, origin, yaw, pitch, true_b, h


@pytest.mark.parametrize("occlude", [False, True])
def test_subpixel_bearing_is_unbiased_and_honest(occlude: bool) -> None:
    cam = CameraModel(2880, 1744, 30.0)
    tpl = disc_template()
    rng = np.random.default_rng(7 if occlude else 3)
    errs, z = [], []
    for _ in range(120):
        mask, origin, yaw, pitch, tb, h = _scene(rng, cam, tpl, occlude=occlude)
        fix = register_sprite(mask, tpl, origin=origin, frame_size=(2880, 1744))
        assert fix.ok, fix.warnings
        pb = error_budget(fix, cam, yaw, pitch, eye_distance_blocks=h, calib=CameraCalibration(0.0, 0.0, 0.0))
        e = (pb.bearing_deg - tb + 180) % 360 - 180
        errs.append(e)
        z.append(e / pb.sigma_deg)
    errs_a = np.array(errs)
    assert abs(errs_a.mean()) < 0.0008
    assert errs_a.std() < (0.004 if occlude else 0.003)
    zr = float(np.sqrt(np.mean(np.square(z))))
    assert 0.5 < zr < 1.8, zr  # the reported sigma is honest (neither 2x optimistic nor useless)


def test_half_texel_correction_matters() -> None:
    """The visible sprite is half a texel right of the entity: ignoring it is a ~0.1 degree bias."""
    cam = CameraModel(2880, 1744, 30.0)
    tpl = disc_template()
    rng = np.random.default_rng(11)
    mask, origin, yaw, pitch, tb, h = _scene(rng, cam, tpl)
    fix = register_sprite(mask, tpl, origin=origin)
    ys, xs = np.nonzero(mask >= 0.5)
    naive_u = origin[0] + 0.5 * (xs.min() + xs.max() + 1)
    naive = bearing_of_pixel(cam, naive_u, fix.entity_px[1], yaw, pitch)[0]
    good = bearing_of_pixel(cam, fix.entity_px[0], fix.entity_px[1], yaw, pitch)[0]
    assert abs(((naive - tb + 180) % 360) - 180) > 0.05
    assert abs(((good - tb + 180) % 360) - 180) < 0.01


def test_clipped_or_tiny_sprite_is_refused() -> None:
    tpl = disc_template()
    m = np.zeros((40, 40))
    m[0:20, 10:30] = 1.0  # touches the crop border
    assert not register_sprite(m, tpl).ok
    assert not register_sprite(np.zeros((10, 10)), tpl).ok


def test_template_from_rgba_and_mirror() -> None:
    rgba = np.zeros((16, 16, 4), dtype=np.uint8)
    rgba[3:13, 2:14, 3] = 255
    t = SpriteTemplate.from_rgba(rgba)
    assert t.col_span == (2.0, 14.0) and t.row_span == (3, 13)
    rgba[3:13, 2:3, 3] = 0
    assert SpriteTemplate.from_rgba(rgba, mirrored=True).col_span == (2.0, 13.0)


# --- precise triangulation (Monte Carlo through the real solver) --------------------------------------------


def test_two_precise_throws_pin_the_chunk_from_1000_blocks(facts) -> None:  # noqa: ANN001
    st = simulate_campaign(facts, scenario="exit_1000", method="precise", throws=2, sidestep=30.0, n=12, seed=5)
    assert st.map_hit >= 0.9
    assert st.throw_err_sd_deg < 0.02
    cur = simulate_campaign(facts, scenario="exit_1000", method="current", throws=2, sidestep=30.0, n=12, seed=5)
    assert cur.map_hit < st.map_hit


# --- F3+C ------------------------------------------------------------------------------------------------------


def test_parse_f3c() -> None:
    r = parse_f3c("/execute in minecraft:overworld run tp @s -123.45 64.00 9.70 -1929.02 12.34")
    assert r is not None and r.dimension == "minecraft:overworld" and r.x == -123.45 and r.yaw_text == "-1929.02"
    assert parse_f3c("hello") is None and parse_f3c(None) is None
    assert parse_f3c("/execute in minecraft:the_nether run tp @s 1 2 3 4 5") is None  # not %.2f


# --- ballistics ------------------------------------------------------------------------------------------------


def test_table_sine_matches_sine() -> None:
    for x in np.linspace(-7, 7, 50):
        assert abs(mc_sin(float(x)) - math.sin(x)) < 2e-4
        assert abs(mc_cos(float(x)) - math.cos(x)) < 2e-4
    d = launch_direction(0.0, 0.0)
    assert d[2] == pytest.approx(1.0) and abs(d[0]) < 1e-6


def test_centre_pitch_hits_without_spread() -> None:
    feet = (0.5, 64.0, 0.5)
    tgt = crystal_box(0.5, 64.0 + 20.0, 60.5)
    p = centre_pitch(feet, tgt.center)
    assert p is not None and -40.0 < p < -18.0  # above the 18-degree sight line: gravity
    start = np.array([feet[0], feet[1] + 1.52, feet[2]])
    hit, when = fly(start, (launch_direction(0.0, p) * 3.0)[None, :], tgt)
    assert bool(hit[0]) and 15 <= int(when[0]) <= 40


def test_hit_probability_falls_with_range_and_snap() -> None:
    feet = (0.5, 64.0, 0.5)
    near = best_aim(feet, crystal_box(0.5, 78.0, 30.5), n=800)
    far = best_aim(feet, crystal_box(0.5, 78.0, 85.5), n=800)
    assert near is not None and far is not None
    assert near.p_hit > 0.98 and far.p_hit < near.p_hit
    assert best_aim(feet, crystal_box(0.5, 100.0, 130.5), n=200) is None  # out of bow range
    loose = hit_probability(feet, crystal_box(0.5, 78.0, 85.5), far.yaw, far.pitch, unc=AimUncertainty(0.2, 0.2, 1.0, 1.0), n=800)
    assert loose < far.p_hit
    assert snap_crystal_y(82.3) == (81.0, pytest.approx(0.3))  # top 79, bedrock 80, crystal feet 81, centre 82


# --- pie-ray ---------------------------------------------------------------------------------------------------


def test_pie_ray_two_stations_locate_the_section() -> None:
    hf = hfov_deg(70.0, 2880, 1744)
    sec = (7, -4)
    stations = [(5.3, 2.7), (5.3 + 30.0, 2.7 - 10.0)]
    obs = []
    for st in stations:
        a, b = visible_interval(st, sec, hf)

        async def probe(yaw: float, a: float = a, b: float = b) -> bool:
            return ((yaw - a) % 360.0) <= ((b - a) % 360.0)

        samples = [(float(y), asyncio.run(probe(float(y)))) for y in np.arange(-180.0, 180.0, 10.0)]
        tr = transitions(samples)
        assert {k for _, _, k in tr} == {"enter", "exit"}
        edges = {k: asyncio.run(bisect_edge(probe, y0, y1, tol_deg=0.05))[0] for y0, y1, k in tr}
        assert abs(((edges["enter"] - a + 180) % 360) - 180) < 0.05
        obs.append(EdgeObservation(st, edges["enter"], edges["exit"], hf, 0.05))
    fix = locate_section(obs, search_radius_blocks=200.0)
    assert fix is not None and fix.section == sec and fix.unique
