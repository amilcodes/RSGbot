"""Elo-band split comparison and MCSR death attribution."""

import pytest

from rsg.core.records import AttemptOutcome, MilestoneSplit
from rsg.eval import benchmarks as bm
from rsg.eval.attribution import (
    PHASE_TO_DEATH_CATEGORY,
    UNATTRIBUTED,
    attempt_segments,
    attribute_deaths,
    campaign_split_comparison,
    compare_segments,
    equivalent_band,
    phase_intervals_from_events,
    phase_intervals_from_splits,
    reached_phases,
    segment_durations,
)
from rsg.eval.testing import RunLogBuilder, death, make_attempt


def test_death_mapping_covers_every_phase_and_prior_category():
    prior = bm.load().death_prior
    from rsg.core.knowledge import PhaseId

    assert set(PHASE_TO_DEATH_CATEGORY) == {p.value for p in PhaseId}
    assert set(PHASE_TO_DEATH_CATEGORY.values()) <= set(prior.shares)
    assert set(prior.shares) - set(PHASE_TO_DEATH_CATEGORY.values()) == set()


def test_intervals_from_events_and_segments():
    b = RunLogBuilder("r").start("h")
    b.phase("overworld_kit", 0).phase("portal", 600, old="overworld_kit").phase("nether_search", 900, old="portal").phase("pearls", 1000, old="nether_search")
    ivs = phase_intervals_from_events(b.events(), end_s=1500, completed=False)
    assert [(i.phase, i.duration_s) for i in ivs] == [("overworld_kit", 600), ("portal", 300), ("nether_search", 100), ("pearls", None)]
    segs = segment_durations(ivs)
    assert segs == {"overworld_to_nether": 900, "to_bastion": 100}  # pearls still open: bastion_to_fortress omitted
    closed = phase_intervals_from_events(b.events(), end_s=1500, completed=True)
    assert closed[-1].duration_s == 500


def test_intervals_from_splits_are_flagged_approximate():
    splits = [MilestoneSplit(milestone_id="a", phase="overworld_kit", igt_seconds=500), MilestoneSplit(milestone_id="b", phase="overworld_kit", igt_seconds=700), MilestoneSplit(milestone_id="c", phase="portal", igt_seconds=1000)]
    ivs = phase_intervals_from_splits(splits, end_s=1200, completed=False)
    assert [(i.phase, i.start_s, i.end_s) for i in ivs] == [("overworld_kit", 0.0, 700), ("portal", 700, None)]
    assert all(i.approximate for i in ivs)
    done = phase_intervals_from_splits(splits, end_s=1200, completed=True)
    assert done[-1].end_s == 1200


def test_equivalent_band_and_comparison():
    t = bm.load().elo
    assert equivalent_band(100, "overworld_to_nether", t) == "2100+"  # 1:40 <= 1:46
    assert equivalent_band(200, "overworld_to_nether", t) == "600-899"  # 3:20 <= 3:29
    assert equivalent_band(10_000, "overworld_to_nether", t) is None
    comps = {c.segment: c for c in compare_segments({"overworld_to_nether": 200}, total_igt_s=3600)}
    assert comps["overworld_to_nether"].equivalent_band == "600-899"
    assert comps["median_finish"].slower_than_all_bands and comps["median_finish"].ratio_to_slowest_band == pytest.approx(3600 / (29 * 60 + 47))
    assert comps["to_bastion"].agent_seconds is None and comps["to_bastion"].n == 0


def test_campaign_split_comparison_uses_completed_runs():
    a = [make_attempt(f"r{i}", index=i, igt_s=2700 + 90 * i) for i in range(3)]
    a.append(make_attempt("dnf", index=3, outcome=AttemptOutcome.STALLED, phases_reached=3))
    comps = {c.segment: c for c in campaign_split_comparison(a)}
    assert comps["median_finish"].agent_seconds == 2790 and comps["median_finish"].n == 3
    assert comps["overworld_to_nether"].n == 3
    events = {"r0": RunLogBuilder("r0").full_run("h", 2700).events()}
    assert attempt_segments(a[0], events["r0"])["end_to_dragon_death"] == pytest.approx(600)


def test_death_attribution_against_prior():
    atts = [make_attempt(f"r{i}", index=i, deaths=[death("pearls", "lava")]) for i in range(8)]
    atts += [make_attempt("e", index=8, deaths=[death("dragon", "fall", dimension="minecraft:the_end", recoverable=True)])]
    atts += [make_attempt("v", index=9, outcome=AttemptOutcome.DIED_UNRECOVERABLE, phases_reached=6, deaths=[death("exit_locate", "void", recoverable=False), death("nowhere")])]
    atts += [make_attempt("nc", index=10, outcome=AttemptOutcome.NOT_CONFIGURED, deaths=[death("pearls")])]
    d = attribute_deaths(atts)
    assert d.attempts == 10 and d.total_deaths == 11 and d.attributed_deaths == 10 and d.unrecoverable == 1
    cats = {c.category: c for c in d.categories}
    assert cats["bastion"].deaths == 8 and cats["bastion"].observed_share == pytest.approx(0.8)
    assert cats["bastion"].expected_deaths == pytest.approx(4.67) and cats["bastion"].ratio_to_prior == pytest.approx(0.8 / 0.467)
    assert cats["bastion"].p_value == pytest.approx(0.0531, abs=1e-3)
    assert cats["fortress"].deaths == 0 and cats[UNATTRIBUTED].deaths == 1
    assert d.by_cause["lava"] == 8 + 1 and d.by_dimension["minecraft:the_end"] == 1
    rates = {r.name: r for r in d.per_run}
    assert rates["runs_with_at_least_one_death"].numerator == 10 and rates["runs_with_at_least_one_death"].prior == 0.44
    bastion = rates["died_in_bastion_given_reached"]
    assert bastion.numerator == 8 and bastion.denominator == 10 and bastion.prior == 0.25
    end = rates["died_in_end_given_reached"]
    assert end.numerator == 1 and end.denominator == 9  # the void run stopped before the End


def test_no_deaths_no_fabricated_shares():
    d = attribute_deaths([make_attempt("a")])
    assert d.total_deaths == 0 and all(c.observed_share is None and c.p_value is None for c in d.categories)


def test_reached_phases():
    a = make_attempt("a", outcome=AttemptOutcome.STALLED, phases_reached=3)
    assert reached_phases(a) == {"overworld_kit", "portal", "nether_search"}
    assert reached_phases(make_attempt("b", outcome=AttemptOutcome.NOT_CONFIGURED)) == set()


def test_death_category_uses_the_dimension():
    from rsg.eval.attribution import death_category

    assert death_category("pearls", "minecraft:the_nether") == "bastion"
    assert death_category("pearls", "minecraft:overworld") == "overworld"  # Overworld enderman fallback
    assert death_category("fortress", "overworld") == "overworld"
    assert death_category("portal", "minecraft:the_nether") == "nether_before_structure"
    assert death_category("stronghold", "minecraft:overworld") == "stronghold"
    assert death_category("exit_locate", "minecraft:overworld") == "blind_travel"
    assert death_category("stronghold", "minecraft:the_end") == "end"
    assert death_category("pearls", None) == "bastion" and death_category("nowhere", "minecraft:overworld") == UNATTRIBUTED
    atts = [make_attempt("a", index=0, deaths=[death("pearls", "enderman", dimension="minecraft:overworld"), death("pearls", "lava")])]
    d = attribute_deaths(atts)
    cats = {c.category: c.deaths for c in d.categories}
    assert cats["bastion"] == 1 and cats["overworld"] == 1
    assert {r.name: r.numerator for r in d.per_run}["died_in_bastion_given_reached"] == 1
    assert "spawn" in d.note
