"""rsg.knowledge (M01): facts, goal graph, foods, the nine phase cards, retrieval, lesson review.

Agent-side (safe to import in a ruleset AGENT process):

* :mod:`.facts` - ``load_fact_base(settings)`` (core facts + ``data/facts`` + validation
  overlays), ``fact_snippet``, ``lint_knowledge`` (``python -m rsg.knowledge lint``).
* :mod:`.goal_graph` - ``GoalGraph`` / ``plan(targets, have)`` / ``missing_for_exit_gate`` /
  ``exit_gate_check`` / the ``knowledge_plan`` strategist tool.
* :mod:`.foods` - ``FoodTable`` and ``food_points(inventory)`` for the overworld exit gate.
* :mod:`.cards` - ``load_cards()`` -> ``CardDeck`` (nine lint-clean phase cards with routes).
* :mod:`.retrieval` - ``KnowledgeRetriever`` (at most three focused modules per call).
* :class:`KnowledgeBase` - everything above, loaded once from ``Settings``.

Offline only (refused by the ruleset import guard in an AGENT process, never imported here):

* ``rsg.knowledge.importers`` - fact importers (REVIEWER, ``FACT_WRITE`` token).
* ``rsg.knowledge.promote`` - the lesson review CLI (REVIEWER, ``LESSON_PROMOTE`` token).
"""

from __future__ import annotations

from dataclasses import dataclass

from rsg.core.config import Settings
from rsg.core.knowledge import FactBase, LessonStore, PhaseTable, load_phase_table
from rsg.core.ruleset import CapabilityToken, Channel, Ruleset

from .cards import CardDeck, CardFile, CardLintError, lint_cards, load_cards
from .facts import cards_dir, fact_snippet, facts_dir, lessons_dir, lint_knowledge, load_fact_base
from .foods import FoodTable, food_budget_gap, food_points, should_eat
from .goal_graph import (
    PLAN_TOOL,
    ExitGateCheck,
    GoalGraph,
    Plan,
    PlanStep,
    call_plan_tool,
    exit_gate_check,
    missing_for_exit_gate,
    plan,
)
from .retrieval import KnowledgeModule, KnowledgeRetriever, ModuleKind, Retrieval


@dataclass(frozen=True)
class KnowledgeBase:
    """The run-time knowledge bundle the runner wires into the supervisor, gates and strategist."""

    facts: FactBase
    phases: PhaseTable
    cards: CardDeck
    graph: GoalGraph
    foods: FoodTable
    retriever: KnowledgeRetriever

    @classmethod
    def load(
        cls,
        settings: Settings | None = None,
        *,
        ruleset: Ruleset | None = None,
        lessons: LessonStore | None = None,
    ) -> "KnowledgeBase":
        """Load facts, phases, cards (strict lint), the goal graph and food table.

        Lessons: pass a ready ``LessonStore``, or a ``ruleset`` that grants ``LESSONS_READ``
        (the store is then opened read-only at ``paths.lessons_dir``). Without either the
        retriever simply omits the lessons module.
        """
        s = settings or Settings.load()
        facts = load_fact_base(s)
        table = load_phase_table()
        cards = load_cards(cards_dir(s), facts=facts, table=table)
        store = lessons
        if store is None and ruleset is not None and ruleset.allows(Channel.LESSONS_READ):
            token: CapabilityToken = ruleset.require(Channel.LESSONS_READ)
            store = LessonStore(lessons_dir(s), token)
        return cls(
            facts=facts,
            phases=table,
            cards=cards,
            graph=GoalGraph(facts),
            foods=FoodTable.from_facts(facts),
            retriever=KnowledgeRetriever(cards, facts, store),
        )


__all__ = [
    "PLAN_TOOL",
    "CardDeck",
    "CardFile",
    "CardLintError",
    "ExitGateCheck",
    "FoodTable",
    "GoalGraph",
    "KnowledgeBase",
    "KnowledgeModule",
    "KnowledgeRetriever",
    "ModuleKind",
    "Plan",
    "PlanStep",
    "Retrieval",
    "call_plan_tool",
    "cards_dir",
    "exit_gate_check",
    "fact_snippet",
    "facts_dir",
    "food_budget_gap",
    "food_points",
    "lessons_dir",
    "lint_cards",
    "lint_knowledge",
    "load_cards",
    "load_fact_base",
    "missing_for_exit_gate",
    "plan",
    "should_eat",
]
