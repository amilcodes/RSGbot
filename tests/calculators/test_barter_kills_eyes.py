"""Barter, kills and eye-budget calculators reproduce the safe-completion report's figures."""

import pytest

from rsg.calculators import barter, eyes, kills
from rsg.calculators.base import FactReader


def within(value: float, target: float, rel: float) -> bool:
    return abs(value - target) <= rel * target


# --- barter ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pearls, median, p90, p95",
    [(12, 44, 97, 116), (14, 52, 107, 128)],
)
def test_ingots_for_pearls_match_report(facts, pearls, median, p90, p95):
    res = barter.barter_ingots_for_target(facts, targets={"ender_pearl": pearls})
    q = res.value["ingot_quantiles"]
    assert within(q["0.5"], median, 0.05) and within(q["0.9"], p90, 0.05) and within(q["0.95"], p95, 0.05)
    assert res.method == "closed_form"
    assert "barter.table_1_16_1" in res.fact_ids_used and "barter.pearl.weight" in res.fact_ids_used


@pytest.mark.parametrize(
    "pearls, blocks, expected",
    [(12, 16, 0.98), (12, 12, 0.93), (12, 4, 0.40), (14, 16, 0.97), (14, 12, 0.90)],
)
def test_pearl_probability_by_gold_blocks(facts, pearls, blocks, expected):
    res = barter.barter_success_probability(facts, targets={"ender_pearl": pearls}, gold_blocks=blocks)
    assert res.value["probability"] == pytest.approx(expected, abs=0.03)
    assert res.value["ingots"] == blocks * 9
    assert "recipe.gold_block_ingots" in res.notes  # local default until a core fact exists


@pytest.mark.parametrize("ingots, expected", [(45, 0.89), (64, 0.955)])
def test_fire_resistance_matches_closed_form(facts, ingots, expected):
    res = barter.barter_success_probability(facts, targets={"fire_resistance": 1}, ingots=ingots)
    p = facts.num("barter.fire_res_any.weight") / facts.num("barter.total_weight")
    assert res.value["probability"] == pytest.approx(1 - (1 - p) ** ingots, abs=1e-9)
    assert res.value["probability"] == pytest.approx(expected, abs=0.005)


def test_string_per_100_ingots_and_expected_pearls(facts):
    res = barter.barter_expected_yield(facts, ingots=100)
    assert res.value["expected"]["string"] == pytest.approx(75, abs=1.0)
    assert res.value["expected"]["ender_pearl"] == pytest.approx(100 * 20 / 423 * 6, rel=1e-6)
    assert sum(res.value["per_ingot_probability"].values()) == pytest.approx(1.0)
    assert res.value["expected_groups"]["fire_resistance"] == pytest.approx(100 * 20 / 423)


def test_ten_obsidian_median(facts):
    res = barter.barter_ingots_for_target(facts, targets={"obsidian": 10})
    assert within(res.value["ingot_quantiles"]["0.5"], 102, 0.05)
    assert res.value["mean_ingots"] == pytest.approx(106, abs=2)


def test_barter_minutes(facts):
    assert barter.barter_time(facts, ingots=100, piglins=5).value["minutes"] == pytest.approx(2.0)
    assert barter.barter_time(facts, ingots=100, piglins=1).value["minutes"] == pytest.approx(10.0)
    default = barter.barter_time(facts, ingots=100)
    assert default.value["piglins"] == 1  # conservative value of the untested booth fact
    assert "booth.barter_throughput" in default.notes


def test_joint_target_and_mean(facts):
    joint = barter.barter_ingots_for_target(facts, targets={"ender_pearl": 12, "fire_resistance": 1})
    q = joint.value["ingot_quantiles"]
    assert within(q["0.5"], 48, 0.05) and within(q["0.9"], 98, 0.05) and within(q["0.95"], 118, 0.05)
    single = barter.barter_ingots_for_target(facts, targets={"ender_pearl": 12})
    assert single.value["mean_ingots"] == pytest.approx(51, abs=1.0)
    assert not single.value["mean_is_lower_bound"]


def test_monte_carlo_agrees_with_exact(facts):
    exact = barter.barter_ingots_for_target(facts, targets={"ender_pearl": 14}).value["ingot_quantiles"]
    mc = barter.barter_monte_carlo(facts, targets={"ender_pearl": 14}, trials=30000, seed=7)
    assert mc.method == "monte_carlo" and mc.seed == 7 and mc.samples == 30000
    for q in ("0.5", "0.9", "0.95"):
        assert within(mc.value["ingot_quantiles"][q], exact[q], 0.05)
    again = barter.barter_monte_carlo(facts, targets={"ender_pearl": 14}, trials=30000, seed=7)
    assert again.value == mc.value


def test_monte_carlo_multi_target_and_baby_loss(facts):
    mc = barter.barter_monte_carlo(facts, targets={"ender_pearl": 12, "fire_resistance": 1}, trials=5000, seed=3, include_baby_loss=True)
    exact = barter.barter_ingots_for_target(facts, targets={"ender_pearl": 12, "fire_resistance": 1}, include_baby_loss=True)
    assert within(mc.value["ingot_quantiles"]["0.5"], exact.value["ingot_quantiles"]["0.5"], 0.08)
    assert mc.value["unfinished_trials"] == 0


def test_baby_loss_scales_ingots(facts):
    base = barter.barter_ingots_for_target(facts, targets={"ender_pearl": 12}).value["mean_ingots"]
    lossy = barter.barter_ingots_for_target(facts, targets={"ender_pearl": 12}, include_baby_loss=True)
    assert lossy.value["mean_ingots"] == pytest.approx(base / (1 - facts.num("piglin.baby_fraction")), rel=0.01)
    assert "piglin.baby_fraction" in lossy.fact_ids_used


def test_combined_pearl_sources(facts):
    kills_only = barter.pearls_combined_probability(facts, target=12, enderman_kills=32)
    assert kills_only.value["probability"] == pytest.approx(0.945, abs=0.003)
    barter_only = barter.pearls_combined_probability(facts, target=12, ingots=144)
    exact = barter.barter_success_probability(facts, targets={"ender_pearl": 12}, ingots=144).value["probability"]
    assert barter_only.value["probability"] == pytest.approx(exact, abs=1e-9)
    both = barter.pearls_combined_probability(facts, target=14, ingots=36, enderman_kills=16)
    assert both.value["probability"] > max(
        barter.pearls_combined_probability(facts, target=14, ingots=36).value["probability"],
        barter.pearls_combined_probability(facts, target=14, enderman_kills=16).value["probability"],
    )


def test_barter_input_validation(facts):
    with pytest.raises(ValueError, match="unknown barter item"):
        barter.barter_success_probability(facts, targets={"diamond": 1}, ingots=10)
    with pytest.raises(ValueError, match="overlaps"):
        barter.barter_success_probability(facts, targets={"fire_resistance": 1, "potion_fire_resistance": 1}, ingots=10)
    with pytest.raises(ValueError):
        barter.barter_success_probability(facts, targets={"ender_pearl": 12})
    with pytest.raises(ValueError):
        barter.barter_ingots_for_target(facts, quantiles=[1.0])
    assert barter.barter_success_probability(facts, targets={"minecraft:ender_pearl": 4}, ingots=0).value["probability"] == 0.0


def test_barter_refuses_inconsistent_facts(with_facts):
    fb = with_facts({"barter.pearl.weight": 10})  # the 1.16.2 value, while the table still says 20
    with pytest.raises(ValueError, match="inconsistent barter facts"):
        barter.barter_ingots_for_target(fb)


def test_barter_follows_the_fact_table(facts, with_facts):
    table = dict(facts.value("barter.table_1_16_1").value)
    table["ender_pearl"] = [10, 2, 4]  # the 1.16.2+ entry
    fb = with_facts(
        {
            "barter.table_1_16_1": table,
            "barter.pearl.weight": 10,
            "barter.pearl.count_range": [2, 4],
            "barter.total_weight": 413,
        }
    )
    newer = barter.barter_ingots_for_target(fb, targets={"ender_pearl": 12}).value["ingot_quantiles"]["0.5"]
    assert newer > 2 * 44


# --- kills ----------------------------------------------------------------------------------------------------------


def test_enderman_and_blaze_kills_match_report(facts):
    e12 = kills.kills_for_drops(facts, mob="enderman", target=12, kills=32)
    assert e12.value["expected_kills"] == 24 and e12.value["probability"] == pytest.approx(0.945, abs=0.003)
    e14 = kills.kills_for_drops(facts, mob="enderman", target=14, kills=36)
    assert e14.value["probability"] == pytest.approx(0.93, abs=0.005)
    b7 = kills.kills_for_drops(facts, mob="blaze", target=7, kills=20)
    assert b7.value["expected_kills"] == 14 and b7.value["probability"] == pytest.approx(0.94, abs=0.005)
    assert b7.fact_ids_used == ("blaze.rod_drop_chance", "blaze.rods_require_player_or_wolf_kill")


def test_kills_for_confidence_is_minimal(facts):
    res = kills.kills_for_drops(facts, mob="enderman", target=12, confidences=[0.9, 0.95])
    for c, n in res.value["kills_for_confidence"].items():
        assert kills.binomial_tail(n, 12, 0.5) >= float(c) > kills.binomial_tail(n - 1, 12, 0.5)


def test_binomial_helpers_edge_cases():
    assert kills.binomial_tail(10, 0, 0.3) == 1.0
    assert kills.binomial_tail(3, 4, 0.3) == 0.0
    assert kills.binomial_tail(100_000, 50_000, 0.5) == pytest.approx(0.5, abs=0.01)  # no overflow
    assert kills.binomial_pmf(5, 5, 1.0) == 1.0 and kills.binomial_pmf(5, 0, 0.0) == 1.0
    with pytest.raises(ValueError):
        kills.kills_for_confidence(5, 0.0, 0.9)
    with pytest.raises(ValueError):
        kills.kills_for_confidence(5, 0.5, 1.0)


def test_kills_follow_the_drop_fact(with_facts):
    fb = with_facts({"enderman.pearl_drop_chance": 0.25})
    assert kills.kills_for_drops(fb, mob="enderman", target=12).value["expected_kills"] == 48


# --- eyes -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("n_eyes, throws, expected", [(14, 4, 0.992), (14, 6, 0.965), (16, 8, 0.997)])
def test_eye_budget_matches_report(facts, n_eyes, throws, expected):
    res = eyes.eyes_budget(facts, eyes=n_eyes, throws=throws)
    assert res.value["probability"] == pytest.approx(expected, abs=0.0015)


def test_all_twelve_needed_and_mean(facts):
    res = eyes.eyes_budget(facts)
    assert res.value["p_need_all_frames"] == pytest.approx(0.28, abs=0.005)
    assert res.value["p_need_all_frames"] == pytest.approx(facts.value("eyes.budget").value["all_12_needed_pct"] / 100, abs=0.005)
    assert res.value["mean_eyes_needed"] == pytest.approx(10.8)
    assert sum(res.value["need_distribution"].values()) == pytest.approx(1.0)


def test_eyes_needed_and_throws_supported(facts):
    assert eyes.eyes_needed(facts, throws=4, confidence=0.99).value["eyes"] == 14
    r8 = eyes.eyes_needed(facts, throws=8, confidence=0.99)
    assert r8.value["eyes"] == 16 and r8.value["blaze_rods"] == 8
    assert eyes.eyes_throws_supported(facts, eyes=14, confidence=0.99).value["max_throws"] == 4
    assert eyes.eyes_throws_supported(facts, eyes=10, confidence=0.99).value["max_throws"] is None


def test_eye_budget_with_observed_prefilled_frames(facts):
    seen = eyes.eyes_budget(facts, eyes=10, throws=0, prefilled=2)
    assert seen.value["probability"] == 1.0
    assert eyes.eyes_budget(facts, eyes=9, throws=0, prefilled=2).value["probability"] == 0.0
    assert eyes.eyes_needed(facts, throws=0, confidence=0.99, prefilled=3).value["eyes"] == 9
    with pytest.raises(ValueError):
        eyes.budget_probability(FactReader(facts), 10, 0, 13)


def test_eyes_follow_the_facts(with_facts):
    fb = with_facts({"eye.shatter_chance": 0.0})
    assert eyes.eyes_needed(fb, throws=10, confidence=0.99).value["eyes"] == 12


# --- bounds, clamping and the jar cross-check ------------------------------------------------------------------------


def test_probabilities_stay_in_unit_interval_for_large_budgets(facts):
    p = barter.barter_success_probability(facts, ingots=1000).value["probability"]
    assert 0.0 <= p <= 1.0 and p == pytest.approx(1.0)
    q = barter.pearls_combined_probability(facts, target=14, ingots=1000).value["probability"]
    assert 0.0 <= q <= 1.0


def test_combined_pearls_with_many_kills_does_not_overflow(facts):
    res = barter.pearls_combined_probability(facts, target=14, ingots=0, enderman_kills=1100)
    assert res.value["probability"] == pytest.approx(1.0)
    few = barter.pearls_combined_probability(facts, target=14, ingots=0, enderman_kills=36).value["probability"]
    assert few == pytest.approx(0.93, abs=0.01)


def test_budget_and_target_bounds(facts):
    with pytest.raises(ValueError, match="exceeds"):
        barter.barter_success_probability(facts, ingots=barter.MAX_INGOTS, gold_blocks=1)
    with pytest.raises(ValueError, match="exceeds"):
        barter.barter_ingots_for_target(facts, targets={"ender_pearl": barter.MAX_TARGET_COUNT + 1})
    with pytest.raises(ValueError, match="too large"):
        barter.barter_ingots_for_target(facts, targets={"ender_pearl": 1000, "string": 1000})


def test_monte_carlo_unfinished_trials_make_high_quantiles_unknown(facts):
    res = barter.barter_monte_carlo(facts, targets={"ender_pearl": 12}, trials=2000, max_ingots=50, quantiles=[0.1, 0.5, 0.9])
    v = res.value
    assert v["unfinished_trials"] > 0 and v["mean_is_lower_bound"] is True
    finished_share = 1 - v["unfinished_trials"] / 2000
    assert v["ingot_quantiles"]["0.9"] is None  # 90% is beyond the finished share
    assert finished_share > 0.1 and v["ingot_quantiles"]["0.1"] is not None and v["ingot_quantiles"]["0.1"] <= 50
    assert "did not finish" in res.notes


def test_monte_carlo_chunks_large_runs(facts, monkeypatch):
    monkeypatch.setattr(barter, "MC_CHUNK_TRIALS", 300)
    chunked = barter.barter_monte_carlo(facts, trials=1000, seed=5)
    assert chunked.samples == 1000 and chunked.value["unfinished_trials"] == 0
    assert 35 <= chunked.value["ingot_quantiles"]["0.5"] <= 55


def test_verify_barter_table_against_a_synthetic_jar_table(facts, jar_table):
    from rsg.calculators.base import FactReader

    r = FactReader(facts)
    assert barter.verify_barter_table(r, {barter.BARTER_TABLE_PATH: jar_table(r)}) == []
    post_1_16_2 = jar_table(r, ender_pearl=(10, 4, 8))
    diffs = barter.verify_barter_table(r, {barter.BARTER_TABLE_PATH: post_1_16_2})
    assert diffs == ["ender_pearl: fact [20, 4, 8] vs jar [10, 4, 8]"]
    with pytest.raises(barter.CalculatorDataError, match="not found"):
        barter.verify_barter_table(r, {})


@pytest.mark.untested_integration
@pytest.mark.skipif(
    not __import__("os").environ.get("RSG__PATHS__CLIENT_JAR_PATH"),
    reason="needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)",
)
def test_fact_barter_table_matches_the_real_jar(facts):
    import os

    from rsg.calculators.tools import open_client_jar

    data = open_client_jar(os.environ["RSG__PATHS__CLIENT_JAR_PATH"])
    assert barter.verify_barter_table(FactReader(facts), data) == []
