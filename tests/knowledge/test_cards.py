"""The nine phase cards: load, budget, lint-clean, deadlines, routes and skills."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from rsg.core.catalogs import load_phase_table
from rsg.core.knowledge import PHASE_CARD_MAX_TOKENS, FallbackKind, PhaseId, estimate_tokens, lint_text_against_rejected_claims
from rsg.knowledge.cards import CardLintError, lint_cards, load_cards
from rsg.knowledge.facts import cards_dir

CARDS = cards_dir()
REQUIRED_ROUTES = {
    "overworld.structureless",
    "portal.cave_lava",
    "pearls.barter",
    "pearls.next_source",
    "pearls.warped_forest_endermen",
    "pearls.overworld_endermen",
}
"""Route ids docs/MODULES.md says the supervisor maps through the phase cards."""


@pytest.fixture(scope="module")
def deck(repo_facts):
    return load_cards(CARDS, facts=repo_facts)


def test_all_nine_cards_load_lint_clean(deck, repo_facts):
    assert deck.phases() == list(PhaseId)
    rep = lint_cards(CARDS, facts=repo_facts)
    assert rep.ok, rep.render()
    assert rep.files_checked == 9


def test_cards_within_budget_and_free_of_rejected_claims(deck):
    for p in PhaseId:
        module = deck.render(p)
        assert estimate_tokens(deck.card(p).render()) <= PHASE_CARD_MAX_TOKENS
        assert estimate_tokens(module) <= PHASE_CARD_MAX_TOKENS
        assert lint_text_against_rejected_claims(module) == []


def test_deadlines_match_phases_yaml_and_fallback_skills_are_allowed(deck):
    table = load_phase_table()
    for spec in table.phases:
        card = deck.card(spec.id)
        assert set(card.deadline_ids) == {d.id for d in spec.deadlines}
        for d in spec.deadlines:
            fb = table.fallback(d.fallback)
            if fb.kind is FallbackKind.SKILL:
                assert fb.target in card.allowed_skills, (spec.id, fb.target)


def test_required_route_ids_map_to_allowed_skills(deck):
    routes = deck.all_routes()
    assert REQUIRED_ROUTES <= set(routes)
    for rid in REQUIRED_ROUTES:
        assert deck.route_skills(rid)
    for p in PhaseId:
        for rid, skills in deck.routes(p).items():
            assert set(skills) <= set(deck.allowed_skills(p)), (p, rid)
    with pytest.raises(KeyError):
        deck.route_skills("nowhere.route")


def test_card_skill_names_follow_the_conventions(deck):
    names = deck.skill_names()
    required_somewhere = {
        "overworld.staircase_down",
        "survival.sleep_or_seal_in",
        "nether.search_step_out",
        "survival.break_line_of_sight",
        "survival.seal_and_eat",
        "endgame.remeasure_stronghold",
        "endgame.stronghold_backtrack",
        "endgame.end_bridge_west",
        "endgame.end_staircase_west",
        "endgame.respawn_and_reenter",
        "survival.death_recovery",
        "endgame.perch_bed",
        "endgame.caged_crystal",
        "nether.enderman_cell_hunt",
        "overworld.enderman_cell_hunt",
    }
    assert required_somewhere <= names
    assert not any("sword" in n for n in names)
    missing = deck.unknown_skills({"survival.eat"})
    assert "overworld_kit" in missing and "survival.eat" not in missing["overworld_kit"]
    assert deck.unknown_skills(names) == {}


def test_card_fact_ids_exist(deck, repo_facts):
    for p in PhaseId:
        for fid in deck.fact_ids(p):
            assert fid in repo_facts


# --- the lint catches each kind of mistake ------------------------------------------------------------------------------


def _copy_cards(tmp_path: Path) -> Path:
    d = tmp_path / "cards"
    shutil.copytree(CARDS, d)
    return d


def _edit(d: Path, phase: str, fn) -> None:
    p = d / f"{phase}.yaml"
    doc = yaml.safe_load(p.read_text())
    fn(doc)
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


@pytest.mark.parametrize(
    "phase,edit,needle",
    [
        ("overworld_kit", lambda d: d["card"]["steps"].append("Seven iron is plenty for the kit."), "RC-S1"),
        ("dragon", lambda d: d["card"]["steps"].append("Detonate the bed from behind a shield."), "RC-S3"),
        ("stronghold", lambda d: d["card"]["steps"].append("The portal room is within five rooms of the start."), "RC-G1"),
        ("end_arrival", lambda d: d["card"]["steps"].append("If stuck, pearl onto the island."), "RC-S10"),
        ("portal", lambda d: d["card"].update(deadline_ids=[]), "deadline_ids"),
        ("overworld_kit", lambda d: d["card"]["allowed_skills"].remove("overworld.staircase_down"), "fallback skill overworld.staircase_down"),
        ("pearls", lambda d: d["routes"].pop("pearls.barter"), "route pearls.barter"),
        ("pearls", lambda d: d["routes"].update({"pearls.extra": ["nether.unlisted_skill"]}), "not in allowed_skills"),
        ("fortress", lambda d: d["card"]["allowed_skills"].append("nether.iron_sword_duel"), "never offered"),
        ("fortress", lambda d: d["card"]["allowed_skills"].append("farming.potatoes"), "module namespace"),
        ("fortress", lambda d: d["fact_ids"].append("no.such_fact"), "unknown fact id"),
        ("dragon", lambda d: d["card"]["steps"].extend(["x" * 900] * 4), "tokens"),
    ],
)
def test_lint_catches_mistakes(tmp_path, repo_facts, phase, edit, needle):
    d = _copy_cards(tmp_path)
    _edit(d, phase, edit)
    rep = lint_cards(d, facts=repo_facts)
    assert not rep.ok and any(needle in p for p in rep.problems), rep.render()
    with pytest.raises(CardLintError):
        load_cards(d, facts=repo_facts)


def test_missing_and_misnamed_cards_are_reported(tmp_path, repo_facts):
    d = _copy_cards(tmp_path)
    (d / "dragon.yaml").unlink()
    (d / "portal.yaml").rename(d / "portal_copy.yaml")
    rep = lint_cards(d, facts=repo_facts)
    assert any("missing card for phase dragon" in p for p in rep.problems)
    assert any("file name must be portal.yaml" in p for p in rep.problems)
    deck = load_cards(d, facts=repo_facts, strict=False)  # non-strict load still works for tooling
    assert PhaseId.DRAGON not in deck.phases()


def test_playbook_details_reviewers_asked_for(deck):
    """Content regressions: dragon ranged kit, fortress finding, piglin anger rule, blaze shield, deltas."""
    pearls = deck.render(PhaseId.PEARLS)
    assert "3+ string" in pearls
    assert "even unseen" in pearls and "unless walled in" not in pearls  # walls do not make breaking gold safe
    exit_ = deck.render(PhaseId.EXIT_LOCATE)
    assert "32 arrows" in exit_ and "32 snowballs" in exit_ and "knowledge_plan" in exit_
    assert {"recipe.bow", "recipe.arrow", "gravel.flint_chance"} <= set(deck.fact_ids(PhaseId.EXIT_LOCATE))
    ns_ = deck.render(PhaseId.NETHER_SEARCH)
    assert "Find fortresses with the Shift+F3 pie chart" in ns_ and "tie-breaker" not in ns_
    assert "basalt deltas" in ns_
    assert "tie-breaker" in deck.render(PhaseId.STRONGHOLD)  # the qualifier belongs to the portal-room search
    assert "raised shield" in deck.render(PhaseId.FORTRESS)
