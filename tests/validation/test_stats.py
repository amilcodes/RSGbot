"""Pass-criterion statistics (exact, scipy-free)."""

import math

import pytest

from rsg.validation import stats as S


def test_basic_descriptives():
    assert S.mean([]) is None and S.median([1, 3]) == 2.0 and S.quantile([1, 2, 3, 4], 0.25) == 1.75
    assert S.spread([2, 5, 3]) == 3 and S.stdev([1]) is None
    assert math.isclose(S.stdev([2, 4, 4, 4, 5, 5, 7, 9]), 2.138, rel_tol=1e-3)
    d = S.describe([1.0, 2.0, 3.0])
    assert d["n"] == 3 and d["min"] == 1.0 and d["max"] == 3.0
    assert S.round_to(3.74, 0.5) == 3.5 and S.round_to(3.75, 0.5) == 4.0 and S.round_to(-1.25, 0.5) == -1.5
    with pytest.raises(ValueError):
        S.quantile([1], 2)


def test_wilson_and_binomial():
    lo, hi = S.wilson_interval(99, 100)
    assert 0.94 < lo < 0.96 and hi > 0.99
    assert S.wilson_interval(0, 0) is None
    with pytest.raises(ValueError):
        S.wilson_interval(5, 3)
    assert S.binomial_two_sided_p(10, 20, 0.5) == pytest.approx(1.0)
    assert S.binomial_two_sided_p(0, 20, 0.5) < 1e-5
    assert S.binomial_two_sided_p(0, 0, 0.5) is None


def test_chi_square_matches_known_quantiles():
    # 95% quantiles: df 1 -> 3.841, df 7 -> 14.067
    assert S.chi2_sf(3.841, 1) == pytest.approx(0.05, abs=1e-3)
    assert S.chi2_sf(14.067, 7) == pytest.approx(0.05, abs=1e-3)
    assert S.chi2_sf(0.0, 3) == 1.0
    uniform = S.chi2_uniform([12, 13, 12, 13, 12, 13, 12, 13])
    assert uniform is not None and uniform.p_value > 0.9
    skewed = S.chi2_uniform([40, 40, 5, 5, 5, 5, 0, 0])
    assert skewed is not None and skewed.p_value < 1e-6
    assert S.chi2_uniform([0, 0]) is None


def test_threshold_selection():
    present = [30, 32, 28, 40, 35, 29, 31, 33, 50, 12]
    absent = [2, 5, 3, 8, 10, 1, 0, 4, 6, 26]
    choice = S.select_threshold(present, absent, tpr_min=0.9, fpr_max=0.1)
    assert choice is not None and choice.tpr >= 0.9 and choice.fpr <= 0.1
    assert choice.threshold in (12.0, 26.0, 28.0)
    assert S.select_threshold([1, 2], [5, 6], tpr_min=0.9, fpr_max=0.1) is None
    assert S.select_threshold([], [1], tpr_min=0.9, fpr_max=0.1) is None
    assert S.threshold_rates([10, 20], [5], 15) == (0.5, 0.0)
