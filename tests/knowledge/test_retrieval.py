"""Retrieval: at most three focused modules; confirmed lessons only; budgets; strategist sections."""

from __future__ import annotations

import pytest

from rsg.core.knowledge import Lesson, LessonScope, LessonStatus, LessonStore, PhaseId
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.core.strategist import MAX_MODULES_LOADED, TOP_LEVEL_GOAL, ContextSection, StrategistRequest, StrategistTrigger
from rsg.knowledge import KnowledgeBase
from rsg.knowledge.cards import load_cards
from rsg.knowledge.facts import load_fact_base
from rsg.knowledge.retrieval import KnowledgeRetriever, ModuleKind, render_fact


@pytest.fixture(scope="module")
def deck(repo_facts):
    return load_cards(facts=repo_facts)


def _lesson(lid: str, text: str, *, status=LessonStatus.CONFIRMED, phases=(PhaseId.PEARLS,), confirmations=1, **kw) -> Lesson:
    return Lesson(
        id=lid,
        kind="warning",
        text=text,
        scope=LessonScope(phases=phases),
        evidence_refs=("runs/r1/events.jsonl#1",),
        created_run="r1",
        created_by="offline_reviewer",
        reviewed_by="offline_reviewer",
        status=status,
        confirmations=confirmations,
        expires_at_run_end=False,
        **kw,
    )


def _store_with(tmp_path, lessons: list[Lesson], *, agent_tokens: bool = True) -> LessonStore:
    for l in lessons:
        (tmp_path / f"{l.id}.json").write_text(l.model_dump_json())
    rs = Ruleset.ruleset_run(TimingTier.PAUSE)
    install_ruleset(rs)
    return LessonStore(tmp_path, *( [rs.require(Channel.LESSONS_READ)] if agent_tokens else []))


def test_card_lessons_and_facts_at_most_three_modules(tmp_path, deck, repo_facts):
    store = _store_with(
        tmp_path,
        [
            _lesson("L-a", "Booth window must face solid floor."),
            _lesson("L-b", "Count ingots before each batch.", confirmations=3),
            _lesson("L-c", "Wall the booth before the first batch.", status=LessonStatus.PROMOTED, confirmations=2, promoted_gate_id="gate.booth.walled"),
            _lesson("L-d", "Fourth lesson in scope."),
            _lesson("L-e", "Fortress-only lesson.", phases=(PhaseId.FORTRESS,)),
        ],
    )
    # a run-loop candidate in scope is never retrieved
    store_rw = LessonStore(tmp_path, Ruleset.ruleset_run(TimingTier.PAUSE).require(Channel.LESSON_CANDIDATE_WRITE))
    store_rw.write_candidate(text="Candidate lesson.", kind="observation", scope=LessonScope(phases=(PhaseId.PEARLS,)), evidence_refs=["e"], run_id="r9")
    r = KnowledgeRetriever(deck, repo_facts, store).retrieve("pearls", fact_ids=["recipe.ender_eye"])
    assert [m.kind for m in r.modules] == [ModuleKind.PHASE_CARD, ModuleKind.LESSONS, ModuleKind.FACTS]
    assert len(r.modules) <= MAX_MODULES_LOADED
    assert r.lesson_ids[0] == "L-c" and len(r.lesson_ids) == 3 and "L-e" not in r.lesson_ids
    assert "Candidate lesson" not in r.module("lessons").text
    assert "recipe.ender_eye" in r.fact_ids and set(deck.fact_ids("pearls")) & set(r.fact_ids)
    assert "PHASE pearls" in r.module(ModuleKind.PHASE_CARD).text


def test_lessons_without_token_are_dropped_not_fabricated(tmp_path, deck, repo_facts):
    store = _store_with(tmp_path, [_lesson("L-a", "Booth window must face solid floor.")], agent_tokens=False)
    r = KnowledgeRetriever(deck, repo_facts, store).retrieve("pearls")
    assert r.module(ModuleKind.LESSONS) is None
    assert any(d.startswith("lessons: unavailable") for d in r.dropped)
    r2 = KnowledgeRetriever(deck, repo_facts, None).retrieve("pearls")
    assert "lessons: no lesson store configured" in r2.dropped


def test_lesson_restating_a_rejected_claim_is_dropped(tmp_path, deck, repo_facts):
    store = _store_with(tmp_path, [_lesson("L-bad", "Seven iron is enough for the kit.", phases=(PhaseId.OVERWORLD_KIT,))])
    r = KnowledgeRetriever(deck, repo_facts, store).retrieve("overworld_kit")
    assert r.module(ModuleKind.LESSONS) is None
    assert any("L-bad" in d and "RC-S1" in d for d in r.dropped)


def test_unknown_rejected_and_over_budget_facts_are_dropped(deck, repo_facts):
    ret = KnowledgeRetriever(deck, repo_facts, None, token_budget=900, max_fact_snippets=40)
    r = ret.retrieve("overworld_kit", fact_ids=["no.such_fact", "barter.pearl.weight_corrupted_40_of_469", *[f"recipe.{s}" for s in ("bucket", "shield", "stick", "furnace")]])
    assert "fact no.such_fact: unknown id" in r.dropped
    assert "fact barter.pearl.weight_corrupted_40_of_469: rejected" in r.dropped
    assert r.token_estimate <= 900 + 10
    assert any("over the token budget" in d for d in r.dropped)
    tight = KnowledgeRetriever(deck, repo_facts, None, max_fact_snippets=2).retrieve("pearls")
    assert len(tight.fact_ids) == 2 and any("snippet limit" in d for d in tight.dropped)


def test_no_phase_and_max_modules(deck, repo_facts):
    r = KnowledgeRetriever(deck, repo_facts, None).retrieve(None, fact_ids=["kit.iron_ingots"])
    assert [m.kind for m in r.modules] == [ModuleKind.FACTS]
    one = KnowledgeRetriever(deck, repo_facts, None).retrieve("dragon", max_modules=1)
    assert [m.kind for m in one.modules] == [ModuleKind.PHASE_CARD]
    assert any("module limit" in d for d in one.dropped)


def test_family_renderers(repo_facts):
    assert render_fact(repo_facts, "recipe.bucket") == "- recipe.bucket: 1 bucket <- 3 iron_ingot (crafting_table) [calculated]"
    barter = render_fact(repo_facts, "loot.summary.gameplay.piglin_bartering")
    assert barter.split(": ", 1)[1].startswith("ender_pearl P=0.05")  # route items first
    # recorded data: conflicting -> the conservative value; shipped: the V13 overlay's measured value
    assert "conservative" in render_fact(load_fact_base(include_overlays=False), "golem.safe_pillar_height")
    assert render_fact(repo_facts, "golem.safe_pillar_height").startswith("- golem.safe_pillar_height = 3 blocks [validated]")


def test_sections_fit_a_strategist_request(deck, repo_facts):
    r = KnowledgeRetriever(deck, repo_facts, None).retrieve("overworld_kit")
    sections = r.sections()
    assert set(sections) == {ContextSection.PHASE_CARD}
    req = StrategistRequest(
        trigger=StrategistTrigger.PHASE_CHANGED,
        stage_epoch=1,
        view_seq=10,
        next_milestone="ow.iron_8",
        sections={
            ContextSection.PROTOCOL: "protocol",
            ContextSection.GOAL: f"{TOP_LEVEL_GOAL}\nNext milestone: ow.iron_8",
            ContextSection.STATE_DIGEST: "{}",
            ContextSection.OPTIONS: "[]",
            **sections,
        },
    )
    assert req.token_estimate <= req.token_budget


def test_knowledge_base_bundle(tmp_path):
    reviewer = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST)
    kb = KnowledgeBase.load(ruleset=reviewer)
    assert kb.graph.plan({"minecraft:shield": 1}).total_consumed("minecraft:iron_ingot") == 1
    assert kb.foods.points("minecraft:bread") == pytest.approx(11.0)
    assert kb.cards.phases() == list(PhaseId)
    assert kb.retriever.lessons is not None  # LESSONS_READ is granted to the TEST role
    r = kb.retriever.retrieve("portal")
    assert r.module(ModuleKind.PHASE_CARD) is not None


@pytest.mark.parametrize("content", ['{"id": "L-x", "kind": "warning"}', "not json at all {"])
def test_corrupt_lesson_file_drops_the_module_not_the_retrieval(tmp_path, deck, repo_facts, content):
    store = _store_with(tmp_path, [_lesson("L-a", "Booth window must face solid floor.")])
    (tmp_path / "L-broken.json").write_text(content)
    r = KnowledgeRetriever(deck, repo_facts, store).retrieve("pearls")
    assert [m.kind for m in r.modules] == [ModuleKind.PHASE_CARD, ModuleKind.FACTS]
    assert any(d.startswith("lessons: unavailable") for d in r.dropped)
    assert ContextSection.PHASE_CARD in r.sections() and ContextSection.LESSONS not in r.sections()
