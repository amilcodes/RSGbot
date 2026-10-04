"""Nether structure and stronghold-ring Monte Carlo calculators reproduce the report's figures."""

import pytest

from rsg.calculators import strongholds, structures


def rel(value: float, target: float, tol: float) -> bool:
    return abs(value - target) <= tol * target


@pytest.fixture(scope="module")
def nether(facts_module):
    return structures.nether_structures_monte_carlo(facts_module, trials=30000, seed=2024)


@pytest.fixture(scope="module")
def facts_module():
    from rsg.core.knowledge import FactBase

    return FactBase.load_core()


def test_no_fortress_in_inner_four_is_exact(facts):
    res = structures.nether_no_fortress_inner_four(facts)
    assert res.value["p_no_fortress"] == pytest.approx(0.6**4)
    assert res.value["p_no_fortress"] == pytest.approx(res.value["fact_value"], abs=0.001)
    assert res.method == "closed_form"


def test_nearest_bastion_and_fortress(nether):
    b, f = nether.value["nearest_bastion"], nether.value["nearest_fortress"]
    assert rel(b["p50"], 275, 0.05) and b["p_within_400"] == pytest.approx(0.84, abs=0.03)
    assert rel(f["p50"], 305, 0.05) and f["p_within_400"] == pytest.approx(0.75, abs=0.03)
    assert b["p_within_256"] == pytest.approx(0.45, abs=0.03) and f["p_within_256"] == pytest.approx(0.37, abs=0.03)
    assert nether.method == "monte_carlo" and nether.seed == 2024 and nether.samples == 30000


def test_best_bastion_then_fortress_path(nether):
    path = nether.value["best_bastion_then_fortress_path"]
    assert rel(path["p50"], 635, 0.10) and rel(path["p90"], 830, 0.10)


def test_records_facts_and_assumptions(nether):
    assert {"nether.region_size", "nether.fortress_probability", "nether.bastion_fails_in_basalt_deltas"} <= set(nether.fact_ids_used)
    assert "nether.bastion_basalt_fail_fraction=0.16 (assumption)" in nether.notes
    assert nether.value["basalt_fail_assumed"] == 0.16


def test_seeded_and_reproducible(facts):
    a = structures.nether_structures_monte_carlo(facts, trials=2000, seed=1)
    b = structures.nether_structures_monte_carlo(facts, trials=2000, seed=1)
    c = structures.nether_structures_monte_carlo(facts, trials=2000, seed=2)
    assert a.value == b.value and a.value != c.value


def test_basalt_assumption_changes_bastion_odds(facts):
    none = structures.nether_structures_monte_carlo(facts, trials=4000, seed=5, basalt_fail=0.0)
    lots = structures.nether_structures_monte_carlo(facts, trials=4000, seed=5, basalt_fail=0.5)
    assert none.value["nearest_bastion"]["p50"] < lots.value["nearest_bastion"]["p50"]
    assert "nether.bastion_basalt_fail_fraction" not in none.notes


def test_quadrant_search_order(facts):
    order = structures.nether_quadrant_search_order(facts).value["order"]
    assert order[0]["quadrant"] == "+x+z" and order[-1]["quadrant"] == "-x-z"
    assert order[0]["structure_box"] == [[0.0, 0.0], [368.0, 368.0]]
    assert {q["quadrant"] for q in order[1:3]} == {"+x-z", "-x+z"}
    shifted = structures.nether_quadrant_search_order(facts, entry_x=400, entry_z=420).value["order"]
    assert {tuple(q["region"]) for q in shifted} == {(0, 0), (0, 1), (1, 0), (1, 1)}  # around corner (432, 432)
    dists = [q["mean_distance"] for q in shifted]
    assert dists == sorted(dists)


def test_region_info(facts):
    v = structures.nether_region_info(facts, x=-10, z=380).value
    assert v["region"] == [-1, 0] and v["structure_start_box"] == [[-432.0, 0.0], [-64.0, 368.0]]
    assert v["in_start_free_strip"] is True
    assert structures.nether_region_info(facts, x=100, z=100).value["in_start_free_strip"] is False


def test_structures_refuse_post_1_18_semantics(with_facts):
    fb = with_facts({"structure.fortress_replaces_failed_bastion": True})
    with pytest.raises(ValueError, match="1.16.1"):
        structures.nether_no_fortress_inner_four(fb)


# --- strongholds ------------------------------------------------------------------------------------------------------


def _sh(facts, **kw):
    return strongholds.stronghold_distance_monte_carlo(facts, trials=60000, seed=99, **kw)


def test_from_origin_matches_report_band_and_fact_band(facts):
    report = _sh(facts, mode="origin", start_radius=300, band=(1408, 2688)).value["distance"]
    assert rel(report["p50"], 1670, 0.03) and rel(report["p90"], 2090, 0.03)
    conservative = _sh(facts, mode="origin").value["distance"]
    # the fact's conservative envelope (1,280-2,816) gives the notes' 1,595 from exactly the origin
    assert rel(conservative["p50"], 1670, 0.08) and rel(conservative["p50"], 1595, 0.02)
    assert rel(conservative["p90"], 2090, 0.08)


def test_blind_portal_at_nether_220(facts):
    d = _sh(facts, mode="blind").value["distance"]
    assert rel(d["p50"], 1080, 0.08) and rel(d["p90"], 1770, 0.08)


def test_educated_travel(facts):
    report_model = _sh(facts, mode="educated", bearing_target="uniform_single", band=(1408, 2688))
    d = report_model.value["distance"]
    assert rel(d["p50"], 320, 0.05) and rel(d["p90"], 800, 0.05)
    assert "simplified model" in report_model.notes
    nearest = _sh(facts, mode="educated", start_radius=300).value["distance"]
    assert 200 < nearest["p50"] < 320  # the eye's real target (nearest of three) leaves less to walk


def test_from_point_and_records(facts):
    res = _sh(facts, mode="from_point", x=1760.0, z=0.0)
    assert res.value["distance"]["p50"] < _sh(facts, mode="origin").value["distance"]["p50"]
    assert res.seed == 99 and res.samples == 60000
    assert "stronghold.first_ring_radius" in res.fact_ids_used
    assert "conservative values used" in res.notes  # the ring band is a conflicting fact
    with pytest.raises(ValueError):
        strongholds.stronghold_distance_monte_carlo(facts, mode="from_point", trials=1000)
    with pytest.raises(ValueError):
        strongholds.stronghold_distance_monte_carlo(facts, band=(3000, 2000), trials=1000)


def test_stronghold_band_follows_validation(with_facts, overlay):
    fb = with_facts(overlays=[overlay("stronghold.first_ring_radius", [1408, 2688])])
    d = strongholds.stronghold_distance_monte_carlo(fb, trials=60000, seed=99).value
    assert d["band"] == [1408, 2688] and rel(d["distance"]["p50"], 1670, 0.03)


def test_region_info_explains_the_strip_is_start_free_only(facts):
    res = structures.nether_region_info(facts, x=420, z=10)
    assert res.value["in_start_free_strip"] is True and "pieces" in res.notes
    desc = structures.nether_region_info.description
    assert "START" in desc and "PIECES" in desc


def test_band_override_is_reported_and_not_marked_conservative(facts):
    res = _sh(facts, mode="origin", band=(1408, 2688))
    assert "stronghold.first_ring_radius" in res.fact_ids_used
    assert "conservative values used" not in res.notes or "stronghold.first_ring_radius" not in res.notes.split("conservative values used")[1]
    assert "band override (1408, 2688) replaces the fact stronghold.first_ring_radius" in res.notes
    assert "V19" in res.notes
    plain = _sh(facts, mode="origin")
    assert "stronghold.first_ring_radius" in plain.notes  # the fact's conservative band, flagged


def test_educated_exit_is_on_the_exit_radius_from_the_origin(facts):
    import numpy as np

    hx, hz = np.array([300.0, -200.0, 0.0]), np.array([0.0, 150.0, 0.0])
    b = np.array([0.3, 2.0, -1.0])
    ex, ez = strongholds.exit_along_bearing(hx, hz, b, 1760.0)
    assert np.allclose(np.hypot(ex, ez), 1760.0)
    # forward along the bearing
    assert np.all((ex - hx) * np.cos(b) + (ez - hz) * np.sin(b) > 0)
    # the home portal must be inside the exit radius
    with pytest.raises(ValueError, match="inside the exit radius"):
        _sh(facts, mode="educated", start_radius=2000)
    # a large home disc still inside the radius gives a sensible remaining walk
    wide = _sh(facts, mode="educated", start_radius=1500).value["distance"]
    assert 150 < wide["p50"] < 600
