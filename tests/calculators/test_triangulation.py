"""Two-ray fix, error model and the clean-room Bayesian solver on synthetic first-ring worlds."""

import math

import numpy as np
import pytest

from rsg.calculators import triangulation as tri
from rsg.calculators.triangulation import BayesianSolver, ThrowObservation, two_ray, yaw_from
from rsg.calculators.base import FactReader
from rsg.core.observation import EyeBehaviour, EyeThrow
from rsg.core.units import Facing, Vec3, yaw_to


def _world(rng: np.random.Generator, band=(1280.0, 2816.0)) -> list[tuple[float, float]]:
    """Three first-ring strongholds (eye targets at chunk (8, 8)), 120 degrees apart."""
    phase = rng.random() * 2 * math.pi
    out = []
    for k in range(3):
        r = band[0] + rng.random() * (band[1] - band[0])
        a = phase + k * 2 * math.pi / 3
        x, z = r * math.cos(a), r * math.sin(a)
        out.append((16 * round((x - 8) / 16) + 8.0, 16 * round((z - 8) / 16) + 8.0))
    return out


def _nearest(world, x, z):
    return min(world, key=lambda s: math.hypot(s[0] - x, s[1] - z))


def _throw(rng, world, x, z, sigma):
    tx, tz = _nearest(world, x, z)
    return ThrowObservation(x=x, z=z, yaw=float(yaw_from(x, z, tx, tz)) + float(rng.normal(0, sigma)))


# --- two-ray ----------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def off():
    """The eye target offset from the core fact base (never a literal)."""
    from rsg.core.knowledge import FactBase

    return tri.eye_target_offset(FactReader(FactBase.load_core()))


def test_two_ray_recovers_an_exact_target_and_snaps(facts, off):
    target = Vec3(1208.0, 70.0, -1592.0)
    p1, p2 = Vec3(10.3, 64, -20.7), Vec3(300.0, 64, 40.0)
    fix = two_ray(p1, yaw_to(p1, target), p2, yaw_to(p2, target), chunk_offset=off)
    assert fix.valid and fix.x == pytest.approx(target.x, abs=1e-6) and fix.z == pytest.approx(target.z, abs=1e-6)
    assert fix.target == (1208.0, -1592.0) and fix.chunk == (75, -100)
    assert fix.s1 == pytest.approx(math.hypot(target.x - p1.x, target.z - p1.z))
    shifted = two_ray(p1, yaw_to(p1, target) + 0.2, p2, yaw_to(p2, target), chunk_offset=off)
    assert shifted.target is not None and abs(shifted.target[0] - 1208) % 16 == 0  # still snapped to a chunk centre


def test_two_ray_report_formula_matches_units_convention(off):
    # throw facing due south (yaw 0) from the origin, and due west (yaw 90) from (100, 50)
    fix = two_ray((0.0, 0.0), 0.0, (100.0, 50.0), 90.0, chunk_offset=off)
    assert fix.valid and fix.x == pytest.approx(0.0, abs=1e-9) and fix.z == pytest.approx(50.0)


def test_two_ray_degenerate_cases(off):
    parallel = two_ray((0, 0), 30.0, (100, 0), 30.0, chunk_offset=off)
    assert not parallel.valid and "parallel" in parallel.reason and parallel.target is None
    behind = two_ray((0.0, 0.0), 0.0, (100.0, -50.0), 90.0, chunk_offset=off)  # intersection at z = -50, behind throw 1
    assert not behind.valid and "behind" in behind.reason


def test_snap_to_chunk_target(off):
    assert off == (8, 8)
    assert tri.snap_to_chunk_target(13.9, -3.0, off) == ((0, -1), (8.0, -8.0))
    assert tri.snap_to_chunk_target(1000.0, 1000.0, (4, 4)) == ((62, 62), (996.0, 996.0))


def test_chunk_offset_is_never_defaulted():
    """The eye target changed in 1.19; callers must pass the fact, so omitting it is an error."""
    with pytest.raises(TypeError):
        tri.snap_to_chunk_target(1.0, 2.0)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        two_ray((0, 0), 0.0, (100, 50), 90.0)  # type: ignore[call-arg]


def test_eye_target_offset_follows_an_overlay(with_facts, overlay):
    fb = with_facts(overlays=[overlay("eye.target_chunk_offset", [0, 0])])
    assert tri.eye_target_offset(FactReader(fb)) == (0, 0)
    res = tri.triangulation_two_ray(fb, x1=0, z1=0, yaw1=0.0, x2=100, z2=900.0, yaw2=90.0)
    assert res.value["target"] == [0.0, 896.0]


def test_two_ray_tool_uses_fact_offsets(facts):
    res = tri.triangulation_two_ray(facts, x1=0, z1=0, yaw1=0.0, x2=100, z2=1000.0 - 100, yaw2=90.0)
    assert res.value["valid"] and res.value["target"] == [8.0, 904.0]
    assert res.value["staircase"] == [4, 900] and res.value["dig_at"] == [3, 899]
    assert set(res.fact_ids_used) == {"eye.target_chunk_offset", "stronghold.staircase_chunk_offset"}
    assert "eye.target_chunk_offset" in res.notes  # untested fact -> conservative value


# --- error model ------------------------------------------------------------------------------------------------------


def test_range_error_matches_report(facts):
    example = facts.value("triangulation.error_example").value
    assert tri.range_error(0.3, 17.5, 1000) == pytest.approx(example["sidestep_17_5"], rel=0.02)
    assert tri.range_error(0.3, 300, 1000) == pytest.approx(example["baseline_300"], rel=0.02)
    assert tri.cross_track_error(0.05, 1500) == pytest.approx(1.3, abs=0.05)
    res = tri.triangulation_range_error(facts, aim_error_deg=0.3, baseline=300, distance=1500)
    assert res.value["range_error"] == pytest.approx(56, abs=1.5)
    with pytest.raises(ValueError):
        tri.range_error(0.3, 0, 1000)


# --- Bayesian solver --------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def solver03():
    from rsg.core.knowledge import FactBase

    return BayesianSolver(FactBase.load_core(), sigma_deg=0.3)


def test_posterior_finds_the_stronghold_with_a_long_baseline(facts):
    rng = np.random.default_rng(11)
    solver = BayesianSolver(facts, sigma_deg=0.1)
    in_top5 = 0
    errors = []
    n = 25
    for _ in range(n):
        world = _world(rng)
        x0, z0 = rng.uniform(-150, 150, 2)
        t1 = _throw(rng, world, x0, z0, 0.1)
        sug = solver.suggest_next_throw([t1], baseline=300)
        assert sug.recommendation == "throw_across_bearing" and sug.walk_distance == 300
        t2 = _throw(rng, world, *sug.point, 0.1)
        post = solver.posterior([t1, t2], top_k=5)
        truth = _nearest(world, t2.x, t2.z)
        in_top5 += any(c.target == truth for c in post.candidates)
        errors.append(math.hypot(post.expected_target[0] - truth[0], post.expected_target[1] - truth[1]))
    assert in_top5 >= 0.8 * n
    assert float(np.median(errors)) < 40


def test_posterior_is_calibrated(facts, solver03):
    """The true chunk lies in the 90% credible set about 90% of the time (honest sigma)."""
    rng = np.random.default_rng(23)
    hits, n = 0, 40
    for _ in range(n):
        world = _world(rng)
        x0, z0 = rng.uniform(-200, 200, 2)
        t1 = _throw(rng, world, x0, z0, 0.3)
        sug = solver03.suggest_next_throw([t1], baseline=300)
        t2 = _throw(rng, world, *sug.point, 0.3)
        post = solver03.posterior([t1, t2], top_k=50)
        truth = _nearest(world, t2.x, t2.z)
        mass = 0.0
        for c in post.candidates:
            mass += c.probability
            if c.target == truth:
                hits += 1
                break
            if mass >= 0.9:
                break
    assert hits >= 0.75 * n


def test_third_throw_near_the_estimate_narrows_it_to_a_few_chunks(facts):
    """Playbook: a third throw within ~150 blocks leaves a handful of chunks; a sinking eye then decides."""
    rng = np.random.default_rng(5)
    solver = BayesianSolver(facts, sigma_deg=0.3)
    top3, spreads = 0, []
    n = 10
    for _ in range(n):
        world = _world(rng)
        t1 = _throw(rng, world, 0.0, 0.0, 0.3)
        t2 = _throw(rng, world, *solver.suggest_next_throw([t1]).point, 0.3)
        post = solver.posterior([t1, t2])
        ex, ez = post.expected_target
        # walk to ~150 blocks short of the estimate, step 100 blocks sideways, and throw again
        b = math.atan2(ez - t2.z, ex - t2.x)
        d = max(0.0, math.hypot(ex - t2.x, ez - t2.z) - 150)
        x3, z3 = t2.x + d * math.cos(b) + 100 * math.sin(b), t2.z + d * math.sin(b) - 100 * math.cos(b)
        t3 = _throw(rng, world, x3, z3, 0.3)
        post3 = solver.posterior([t1, t2, t3])
        truth = _nearest(world, x3, z3)
        top3 += any(c.target == truth for c in post3.candidates[:3])
        spreads.append(post3.spread_blocks)
        assert post3.spread_blocks < post.spread_blocks
    assert top3 >= n - 1
    assert float(np.median(spreads)) < 25


def test_sinking_eye_pins_the_chunk(facts):
    solver = BayesianSolver(facts, sigma_deg=0.5)
    truth = (1608.0, 520.0)
    near = (truth[0] - 5.0, truth[1] + 6.0)
    throws = [
        ThrowObservation(x=0, z=0, yaw=float(yaw_from(0, 0, *truth))),
        ThrowObservation(x=near[0], z=near[1], yaw=float(yaw_from(*near, *truth)), behaviour="sinking"),
    ]
    post = solver.posterior(throws)
    assert post.candidates[0].target == truth and post.map_probability > 0.9
    assert all(math.hypot(c.target[0] - near[0], c.target[1] - near[1]) <= 12 for c in post.candidates if c.probability > 0.01)
    staircase = post.candidates[0].staircase
    assert staircase == (truth[0] - 4, truth[1] - 4)


def test_outlier_throw_is_flagged_not_fatal(facts):
    rng = np.random.default_rng(3)
    world = _world(rng)
    solver = BayesianSolver(facts, sigma_deg=0.1, outlier_prob=0.02)
    t1 = _throw(rng, world, 0.0, 0.0, 0.1)
    t2 = _throw(rng, world, *solver.suggest_next_throw([t1]).point, 0.1)
    bad = ThrowObservation(x=t2.x + 20, z=t2.z, yaw=t2.yaw + 25.0)  # moved while throwing
    post = solver.posterior([t1, t2, bad])
    truth = _nearest(world, t2.x, t2.z)
    assert math.hypot(post.expected_target[0] - truth[0], post.expected_target[1] - truth[1]) < 60
    assert any("throw 2" in w for w in post.warnings)
    strict = BayesianSolver(facts, sigma_deg=0.1, outlier_prob=0.0).posterior([t1, t2, bad])
    assert math.hypot(strict.expected_target[0] - truth[0], strict.expected_target[1] - truth[1]) > 60


def test_single_throw_posterior_lies_along_the_ray(facts, solver03):
    yaw = -120.0
    post = solver03.posterior([ThrowObservation(x=0, z=0, yaw=yaw)], top_k=20)
    for c in post.candidates:
        assert abs(tri.wrap_degrees(float(yaw_from(0, 0, *c.target)) - yaw)) < 1.5
        assert 1100 <= math.hypot(*c.target) <= 3000
    assert any("one throw" in w for w in post.warnings)
    assert post.map_probability < 0.2


def test_von_mises_matches_normal_for_small_sigma(facts):
    rng = np.random.default_rng(9)
    world = _world(rng)
    throws = [_throw(rng, world, 0.0, 0.0, 0.2), _throw(rng, world, 250.0, -150.0, 0.2)]
    a = BayesianSolver(facts, sigma_deg=0.2, likelihood="normal").posterior(throws)
    b = BayesianSolver(facts, sigma_deg=0.2, likelihood="von_mises").posterior(throws)
    assert a.candidates[0].target == b.candidates[0].target
    assert a.map_probability == pytest.approx(b.map_probability, abs=0.02)


def test_go_confirm_when_confident(facts):
    solver = BayesianSolver(facts, sigma_deg=0.02)
    truth = (-1408.0 + 8, 896.0 + 8)
    throws = [
        ThrowObservation(x=0, z=0, yaw=float(yaw_from(0, 0, *truth))),
        ThrowObservation(x=-600, z=200, yaw=float(yaw_from(-600, 200, *truth))),
    ]
    sug = solver.suggest_next_throw(throws)
    assert sug.recommendation == "go_confirm" and sug.point == truth
    assert sug.walk_distance == pytest.approx(math.hypot(truth[0] + 600, truth[1] - 200))


def test_second_ring_zone_warns_and_inputs_are_validated(facts, solver03):
    # beyond the computed safe radius a second-ring stronghold may be the nearest: warn
    assert 2000 < solver03.ring2_safe < 2800
    post = solver03.posterior([ThrowObservation(x=2600, z=0, yaw=90.0), ThrowObservation(x=2600, z=300, yaw=95.0)])
    assert any("second-ring" in w for w in post.warnings)
    assert post.ring2_safe_radius == pytest.approx(solver03.ring2_safe)
    # far beyond it no first-ring candidate can be the nearest stronghold: fail closed
    with pytest.raises(ValueError, match="second-ring"):
        solver03.posterior([ThrowObservation(x=6000, z=0, yaw=90.0), ThrowObservation(x=6000, z=300, yaw=95.0)])
    # near the origin nothing is said about the second ring
    near = solver03.posterior([ThrowObservation(x=0, z=0, yaw=-150.0), ThrowObservation(x=300, z=50, yaw=-158.0)])
    assert not any("second-ring" in w for w in near.warnings)
    with pytest.raises(ValueError):
        solver03.posterior([])
    with pytest.raises(ValueError):
        BayesianSolver(facts, sigma_deg=0)
    with pytest.raises(ValueError):
        BayesianSolver(facts, outlier_prob=1.0)


def test_from_eye_throw():
    t = EyeThrow(
        throw_id=1,
        thrown_from=Vec3(10.5, 70, -3.2),
        aligned_facing=Facing(-37.25, -10.0),
        alignment_error_deg=0.04,
        behaviour=EyeBehaviour.SINKING,
    )
    # the residual is added in quadrature to the honest base sigma, never replacing it
    obs = ThrowObservation.from_eye_throw(t)
    assert obs is not None and obs.sigma_deg == pytest.approx(math.hypot(tri.DEFAULT_SIGMA_DEG, 0.04))
    assert obs.behaviour == "sinking" and (obs.x, obs.z, obs.yaw) == (10.5, -3.2, -37.25)
    floored = ThrowObservation.from_eye_throw(t, base_sigma_deg=0.0, min_sigma_deg=0.1)
    assert floored == ThrowObservation(x=10.5, z=-3.2, yaw=-37.25, sigma_deg=0.1, behaviour="sinking")
    assert ThrowObservation.from_eye_throw(EyeThrow(throw_id=2)) is None
    # no residual: the solver's own sigma applies
    bare = ThrowObservation.from_eye_throw(t.model_copy(update={"alignment_error_deg": None}))
    assert bare is not None and bare.sigma_deg is None


@pytest.mark.parametrize("bad", [46.0, 400.0, float("nan"), float("inf"), -0.1])
def test_from_eye_throw_drops_unusable_residuals(bad):
    t = EyeThrow(throw_id=1, thrown_from=Vec3(0, 70, 0), aligned_facing=Facing(10.0, 0.0), alignment_error_deg=bad)
    assert ThrowObservation.from_eye_throw(t) is None


def test_tiny_per_throw_sigma_never_narrows_the_honest_sigma(facts, solver03):
    rng = np.random.default_rng(31)
    world = _world(rng)
    t1 = _throw(rng, world, 0.0, 0.0, 0.3)
    t2 = _throw(rng, world, 300.0, 0.0, 0.3)
    honest = solver03.posterior([t1, t2])
    tiny = [t.model_copy(update={"sigma_deg": 0.01}) for t in (t1, t2)]
    claimed = solver03.posterior(tiny)
    assert claimed.map_probability == pytest.approx(honest.map_probability)
    assert claimed.spread_blocks == pytest.approx(honest.spread_blocks)
    assert claimed.min_sigma_deg == 0.3
    # a LARGER per-throw sigma does widen it
    wide = solver03.posterior([t.model_copy(update={"sigma_deg": 1.0}) for t in (t1, t2)])
    assert wide.spread_blocks > honest.spread_blocks


def test_calibrated_when_perception_understates_its_residual(facts, solver03):
    """True aim error 0.2 deg while perception claims 0.01: the MAP must stay honest."""
    rng = np.random.default_rng(47)
    n, hits, claimed_mass = 30, 0, 0.0
    for _ in range(n):
        world = _world(rng)
        x0, z0 = rng.uniform(-150, 150, 2)
        throws = []
        for x, z in ((x0, z0), (x0 + 300.0, z0 + 60.0)):
            tx, tz = _nearest(world, x, z)
            yaw = yaw_to(Vec3(x, 64, z), Vec3(tx, 64, tz)) + float(rng.normal(0, 0.2))
            et = EyeThrow(throw_id=len(throws), thrown_from=Vec3(x, 64, z), aligned_facing=Facing(yaw, 0.0), alignment_error_deg=0.01)
            obs = ThrowObservation.from_eye_throw(et, base_sigma_deg=0.0)
            assert obs is not None and obs.sigma_deg == pytest.approx(0.01)
            throws.append(obs)
        post = solver03.posterior(throws, top_k=1)
        hits += post.candidates[0].target == _nearest(world, *throws[-1].model_dump(include={"x", "z"}).values())
        claimed_mass += post.map_probability
    # the mean claimed MAP probability may not exceed the observed MAP hit rate by much
    assert claimed_mass / n <= hits / n + 0.15


def test_solver_end_to_end_with_core_conventions(facts):
    """Throws built with rsg.core.units.yaw_to and perception's EyeThrow/Facing, not the module's own yaw_from."""
    target = Vec3(-1592.0, 70, 1208.0)  # chunk eye-target (16i + 8, 16j + 8) in the first ring
    positions = [Vec3(20.0, 64, -10.0), Vec3(200.0, 64, 230.0)]  # 300 blocks across the bearing
    throws = []
    for i, pos in enumerate(positions):
        et = EyeThrow(throw_id=i, thrown_from=pos, aligned_facing=Facing(yaw_to(pos, target), -20.0), alignment_error_deg=0.0)
        obs = ThrowObservation.from_eye_throw(et, base_sigma_deg=0.0)  # zero residual -> the solver's sigma
        assert obs is not None and obs.sigma_deg is None
        throws.append(obs)
    post = BayesianSolver(facts, sigma_deg=0.05).posterior(throws)
    best = post.candidates[0]
    assert best.target == (target.x, target.z)
    assert all(abs(r) < 1e-3 for r in best.residuals_deg)
    # explicit compass check of the convention: yaw 90 looks west (-X), yaw 0 south (+Z)
    assert yaw_to(Vec3(0, 0, 0), Vec3(-10, 0, 0)) == pytest.approx(90.0)
    assert yaw_to(Vec3(0, 0, 0), Vec3(0, 0, 10)) == pytest.approx(0.0)


def test_band_snap_is_not_counted_twice(facts, with_facts, overlay):
    cons = BayesianSolver(facts)
    assert cons.band_includes_snap and cons.snap == 0.0 and (cons.r0, cons.r1) == (1280.0, 2816.0)
    radii = np.hypot(cons._cx, cons._cz)
    assert radii.min() >= 1280.0 and radii.max() <= 2816.0
    # a validated generator band (pre-snap) is blurred by the biome snap
    fb = with_facts(overlays=[overlay("stronghold.first_ring_radius", [1408, 2688])])
    gen = BayesianSolver(fb)
    assert not gen.band_includes_snap and gen.snap == 7 * 16
    assert np.hypot(gen._cx, gen._cz).min() < 1408.0 - 100
    res = tri.triangulate_stronghold(fb, throws=[ThrowObservation(x=0, z=0, yaw=-150.0)])
    assert "biome snap" in res.notes and "stronghold.biome_snap_chunks" in res.notes


def test_candidate_cap_reports_the_skipped_mass(facts):
    throws = [ThrowObservation(x=0, z=0, yaw=-150.0)]
    full = BayesianSolver(facts, outlier_prob=0.3).posterior(throws)
    assert full.dropped_mass_bound == 0.0 and not any("cap" in w for w in full.warnings)
    capped = BayesianSolver(facts, outlier_prob=0.3, max_prior_candidates=5000).posterior(throws)
    assert capped.dropped_mass_bound > 0.0 and any("candidate cap" in w for w in capped.warnings)


def test_second_ring_factor_only_applies_far_out(facts):
    solver = BayesianSolver(facts)
    cx, cz = solver._cx[:500], solver._cz[:500]
    near = solver._ring2_factor(np.hypot(cx[:, None] - 0.0, cz[:, None] - 0.0), np.array([0.0]), np.array([0.0]))
    assert np.all(near == 1.0)
    px, pz = np.array([2500.0]), np.array([0.0])
    far = solver._ring2_factor(np.hypot(cx[:, None] - px, cz[:, None] - pz), px, pz)
    assert far.min() < 1.0 and far.max() <= 1.0


def test_tool_wrappers(facts):
    throws = [{"x": 0, "z": 0, "yaw": -150.0}, {"x": 300, "z": 50, "yaw": -158.0}]
    res = tri.triangulate_stronghold(facts, throws=[ThrowObservation(**t) for t in throws], top_k=3)
    assert res.method == "bayesian" and len(res.value["candidates"]) == 3
    assert {"stronghold.first_ring_radius", "stronghold.first_ring_count", "eye.target_chunk_offset"} <= set(res.fact_ids_used)
    assert "already contains biome snapping" in res.notes
    assert "stronghold.second_ring_radius" in res.notes  # pending local defaults are reported
    sug = tri.suggest_next_throw(facts, throws=[ThrowObservation(**throws[0])])
    assert sug.value["recommendation"] == "throw_across_bearing"
    assert sug.value["walk_distance"] == 300
