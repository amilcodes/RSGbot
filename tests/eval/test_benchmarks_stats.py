import math

import pytest

from rsg.core.knowledge import PhaseId
from rsg.core.ruleset import TimingTier
from rsg.eval import benchmarks as bm
from rsg.eval.errors import BenchmarkDataError
from rsg.eval.stats import (
    binomial_pmf,
    binomial_two_sided_p,
    describe,
    fisher_exact_two_sided,
    median,
    min_successes_for_rate,
    quantile,
    rate,
    wilson_interval,
)


def test_parse_and_format_mmss():
    assert bm.parse_mmss("1:46") == 106
    assert bm.parse_mmss("29:47") == 29 * 60 + 47
    assert bm.parse_mmss("1:02:03") == 3723
    assert bm.format_mmss(106) == "1:46"
    assert bm.format_mmss(3723) == "1:02:03"
    assert bm.format_mmss(None) == "-"
    with pytest.raises(BenchmarkDataError):
        bm.parse_mmss("abc")


def test_pass_bars_come_from_core_data():
    b = bm.load()
    pause = b.pass_bar(TimingTier.PAUSE)
    real = b.pass_bar("realtime")
    assert pause.completion_rate_min == 0.90 and pause.consecutive_fresh_unfiltered_seeds_min == 100
    assert pause.igt_cap_minutes == 90 and real.igt_cap_minutes == 60
    assert pause.expected_igt_minutes == (45, 90) and real.median_target_minutes == (20, 40)
    assert not pause.resets_allowed and pause.frozen_build and pause.publish_every_attempt
    assert b.set_piece_pass_rate_after_retries_min == 0.99
    assert b.hybrid_ladder_max_drop_points == 5


def test_elo_table_ordered_fastest_first_and_mapping_complete():
    b = bm.load()
    assert b.elo.band_order[0] == "2100+" and b.elo.band_order[-1] == "Below 600"
    assert b.elo.median("2100+", "median_finish") == 9 * 60 + 15
    assert set(b.phase_to_segment) == {p.value for p in PhaseId}
    assert set(b.phase_to_segment.values()) <= set(b.elo.phase_segments)
    assert "median_finish" not in b.elo.phase_segments


def test_death_prior_and_catalogues():
    b = bm.load()
    assert b.death_prior.shares["bastion"] == pytest.approx(0.467)
    assert b.death_prior.per_run["died_in_bastion_given_reached"] == 0.25
    assert [x.id for x in b.six_builds][0] == "B1_validation_world" and len(b.six_builds) == 6
    assert b.ablations["arbiter"] == ("coded", "jev_hosted_or_openjev", "random")
    assert b.fast_mode.targets_minutes == (15, 10)


def test_malformed_benchmarks_rejected():
    from rsg.core.catalogs import load_benchmarks

    doc = load_benchmarks()
    doc["elo_band_splits"]["bands"]["2100+"] = doc["elo_band_splits"]["bands"]["2100+"][:-1]
    with pytest.raises(BenchmarkDataError):
        bm.Benchmarks.from_doc(doc)
    doc = load_benchmarks()
    doc["phase_to_segment"]["nonexistent_phase"] = "to_bastion"
    with pytest.raises(ValueError):
        bm.Benchmarks.from_doc(doc)
    doc = load_benchmarks()
    del doc["pass_bars"]
    with pytest.raises(BenchmarkDataError):
        bm.Benchmarks.from_doc(doc)


def test_wilson_interval_known_values():
    lo, hi = wilson_interval(90, 100)
    assert lo == pytest.approx(0.8256, abs=1e-3) and hi == pytest.approx(0.9448, abs=1e-3)
    lo, hi = wilson_interval(0, 10)
    assert lo == 0.0 and hi == pytest.approx(0.2775, abs=1e-3)
    assert wilson_interval(0, 0) is None
    with pytest.raises(ValueError):
        wilson_interval(5, 3)


def test_binomial_and_fisher():
    assert sum(binomial_pmf(k, 10, 0.3) for k in range(11)) == pytest.approx(1.0)
    assert binomial_two_sided_p(5, 10, 0.5) == pytest.approx(1.0)
    # 0 of 20 with p = 0.467 is extremely unlikely
    assert binomial_two_sided_p(0, 20, 0.467) < 1e-4
    assert binomial_two_sided_p(0, 0, 0.5) is None
    # classic tea-tasting table [[3,1],[1,3]]: two-sided p = 0.4857
    assert fisher_exact_two_sided(3, 1, 1, 3) == pytest.approx(0.4857, abs=1e-3)
    assert fisher_exact_two_sided(10, 0, 0, 10) == pytest.approx(2 / math.comb(20, 10), rel=1e-6)
    assert fisher_exact_two_sided(0, 0, 0, 0) is None


def test_quantiles_and_helpers():
    assert median([3, 1, 2]) == 2
    assert median([]) is None
    assert quantile([1, 2, 3, 4], 0.5) == 2.5
    assert quantile([0, 10], 0.9) == pytest.approx(9.0)
    assert rate(1, 0) is None and rate(1, 4) == 0.25
    assert min_successes_for_rate(0.9, 100) == 90
    assert min_successes_for_rate(0.99, 100) == 99
    assert min_successes_for_rate(0.9, 7) == 7
    d = describe([1.0, 2.0, 3.0])
    assert d["median"] == 2.0 and d["max"] == 3.0
    assert describe([])["median"] is None
