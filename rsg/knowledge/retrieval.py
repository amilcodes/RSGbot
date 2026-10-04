"""Focused knowledge for one strategist call: at most three modules, a few thousand tokens.

The evidence (safe-completion report, "Put knowledge in gates and tables"; SkillsBench) is
that at most three focused modules beat larger bundles, so a retrieval returns at most
:data:`rsg.core.strategist.MAX_MODULES_LOADED` modules, in this fixed order:

1. ``phase_card`` - the current phase card with its routes and skills (``ContextSection.PHASE_CARD``);
2. ``lessons`` - at most three offline-confirmed or promoted lessons in scope, through
   :meth:`LessonStore.retrieve` (never run-loop candidates; ``ContextSection.LESSONS``);
3. ``facts`` - version-pinned fact snippets by id: the card's ``fact_ids`` plus any the
   caller asks for, rendered with the value to USE (conservative when untested).

Nothing is fabricated: without a ``LESSONS_READ`` token, or when a lesson file is malformed
or unreadable, the lessons module is omitted and the omission is recorded in ``dropped``
(the strategist context still builds); unknown fact ids are dropped and recorded too.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Iterable, Sequence

from pydantic import BaseModel, ConfigDict, ValidationError

from rsg.core.errors import CapabilityError, PrivilegedChannelForbidden
from rsg.core.knowledge import (
    PHASE_CARD_MAX_TOKENS,
    FactBase,
    FactStatus,
    Lesson,
    LessonStore,
    PhaseId,
    RejectedClaim,
    estimate_tokens,
    lint_text_against_rejected_claims,
    load_rejected_claims,
)
from rsg.core.strategist import CONTEXT_TOKEN_BUDGET, MAX_LESSONS_IN_CONTEXT, MAX_MODULES_LOADED, ContextSection

from .cards import CardDeck
from .facts import fact_snippet
from .schema import LootSummaryValue, RecipeValue, bare

DEFAULT_KNOWLEDGE_BUDGET = CONTEXT_TOKEN_BUDGET // 2
"""Token budget for all retrieved modules together (half the strategist context)."""

MAX_FACT_SNIPPETS = 16
LOOT_ITEMS_SHOWN = 6
LOOT_FOCUS_ITEMS: tuple[str, ...] = (
    "minecraft:ender_pearl",
    "minecraft:potion[fire_resistance]",
    "minecraft:splash_potion[fire_resistance]",
    "minecraft:string",
    "minecraft:obsidian",
    "minecraft:iron_ingot",
    "minecraft:gold_ingot",
    "minecraft:flint_and_steel",
    "minecraft:blaze_rod",
)
"""Route items a loot snippet always shows first when the table can produce them."""


class ModuleKind(StrEnum):
    PHASE_CARD = "phase_card"
    LESSONS = "lessons"
    FACTS = "facts"


class KnowledgeModule(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ModuleKind
    title: str
    text: str
    refs: tuple[str, ...]  # card phase id, lesson ids or fact ids

    @property
    def token_estimate(self) -> int:
        return estimate_tokens(self.text)


class Retrieval(BaseModel):
    """The modules for one call plus what was left out and why."""

    model_config = ConfigDict(frozen=True)

    phase: str | None
    modules: tuple[KnowledgeModule, ...]
    dropped: tuple[str, ...] = ()

    def module(self, kind: ModuleKind | str) -> KnowledgeModule | None:
        k = ModuleKind(kind)
        return next((m for m in self.modules if m.kind is k), None)

    @property
    def lesson_ids(self) -> tuple[str, ...]:
        m = self.module(ModuleKind.LESSONS)
        return () if m is None else m.refs

    @property
    def fact_ids(self) -> tuple[str, ...]:
        m = self.module(ModuleKind.FACTS)
        return () if m is None else m.refs

    @property
    def token_estimate(self) -> int:
        return sum(m.token_estimate for m in self.modules)

    def sections(self) -> dict[ContextSection, str]:
        """Text for the strategist context: card + fact table under PHASE_CARD, lessons under LESSONS."""
        out: dict[ContextSection, str] = {}
        card = self.module(ModuleKind.PHASE_CARD)
        facts = self.module(ModuleKind.FACTS)
        body = [m.text for m in (card, facts) if m is not None]
        if body:
            out[ContextSection.PHASE_CARD] = "\n\n".join(body)
        lessons = self.module(ModuleKind.LESSONS)
        if lessons is not None:
            out[ContextSection.LESSONS] = lessons.text
        return out


def render_fact(facts: FactBase, fact_id: str) -> str:
    """One snippet line; recipes and loot summaries get a compact family-specific form."""
    status = facts.effective_status(fact_id)
    f = facts.get(fact_id)
    if status is not FactStatus.REJECTED and fact_id.startswith("recipe."):
        r = RecipeValue.model_validate(facts.value(fact_id).value)
        ins = " + ".join(f"{i.count} {'/'.join(bare(a) for a in i.any_of)}" for i in r.ingredients)
        return f"- {fact_id}: {r.count} {bare(r.result)} <- {ins} ({r.station}) [{status.value}]"
    if status is not FactStatus.REJECTED and fact_id.startswith("loot.summary."):
        s = LootSummaryValue.model_validate(facts.value(fact_id).value)
        focus = [(k, s.items[k]) for k in LOOT_FOCUS_ITEMS if k in s.items]
        rest = sorted(((k, v) for k, v in s.items.items() if k not in LOOT_FOCUS_ITEMS), key=lambda kv: (-kv[1].mean, kv[0]))
        top = (focus + rest)[:LOOT_ITEMS_SHOWN]
        items = "; ".join(f"{bare(k)} P={v.p_any:.2f} mean={v.mean:.2f}" for k, v in top)
        return f"- {fact_id}: {items} [{status.value}]: {f.title}"
    return fact_snippet(facts, fact_id)


def render_lesson(lesson: Lesson) -> str:
    scope = []
    if lesson.scope.phases:
        scope.append("phases " + "/".join(p.value for p in lesson.scope.phases))
    if lesson.scope.dimensions:
        scope.append("dims " + "/".join(lesson.scope.dimensions))
    if lesson.scope.skills:
        scope.append("skills " + "/".join(lesson.scope.skills))
    where = f"; {', '.join(scope)}" if scope else ""
    text = " ".join(lesson.text.split())
    return f"- [{lesson.id}] ({lesson.kind}, {lesson.status.value} x{lesson.confirmations}{where}) {text}"


class KnowledgeRetriever:
    """Assembles :class:`Retrieval` objects from the card deck, the lesson store and the fact base."""

    def __init__(
        self,
        cards: CardDeck,
        facts: FactBase,
        lessons: LessonStore | None = None,
        *,
        claims: Sequence[RejectedClaim] | None = None,
        token_budget: int = DEFAULT_KNOWLEDGE_BUDGET,
        max_fact_snippets: int = MAX_FACT_SNIPPETS,
    ) -> None:
        self.cards = cards
        self.facts = facts
        self.lessons = lessons
        self.claims = list(claims) if claims is not None else load_rejected_claims()
        self.token_budget = token_budget
        self.max_fact_snippets = max_fact_snippets

    def retrieve(
        self,
        phase: PhaseId | str | None,
        *,
        dimension: str | None = None,
        skill: str | None = None,
        run_index: int | None = None,
        fact_ids: Iterable[str] = (),
        include_card_facts: bool = True,
        max_modules: int = MAX_MODULES_LOADED,
    ) -> Retrieval:
        """At most ``max_modules`` (never more than MAX_MODULES_LOADED) modules within the token budget."""
        max_modules = min(max_modules, MAX_MODULES_LOADED)
        dropped: list[str] = []
        modules: list[KnowledgeModule] = []
        pid = PhaseId(phase) if phase is not None else None

        if pid is not None and pid in self.cards:
            text = self.cards.render(pid)
            modules.append(KnowledgeModule(kind=ModuleKind.PHASE_CARD, title=f"phase card {pid.value}", text=text, refs=(pid.value,)))
        elif pid is not None:
            dropped.append(f"phase card {pid.value}: no card loaded")

        lesson_module = self._lessons(pid, dimension, skill, run_index, dropped)
        if lesson_module is not None:
            modules.append(lesson_module)

        wanted: list[str] = []
        if include_card_facts and pid is not None and pid in self.cards:
            wanted += list(self.cards.fact_ids(pid))
        wanted += [f for f in fact_ids if f not in wanted]
        used = sum(m.token_estimate for m in modules)
        fact_module = self._facts(wanted, self.token_budget - used, dropped)
        if fact_module is not None:
            modules.append(fact_module)

        if len(modules) > max_modules:
            for m in modules[max_modules:]:
                dropped.append(f"module {m.kind.value}: over the {max_modules}-module limit")
            modules = modules[:max_modules]
        return Retrieval(phase=pid.value if pid else None, modules=tuple(modules), dropped=tuple(dropped))

    # -- parts ----------------------------------------------------------------------------------------------
    def _lessons(
        self, pid: PhaseId | None, dimension: str | None, skill: str | None, run_index: int | None, dropped: list[str]
    ) -> KnowledgeModule | None:
        if self.lessons is None:
            dropped.append("lessons: no lesson store configured")
            return None
        try:
            found = self.lessons.retrieve(pid.value if pid else None, dimension=dimension, skill=skill, run_index=run_index)
        except (PrivilegedChannelForbidden, CapabilityError) as exc:
            dropped.append(f"lessons: unavailable ({exc})")
            return None
        except (ValidationError, ValueError, OSError) as exc:  # a malformed / unreadable lesson file
            first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            dropped.append(f"lessons: unavailable ({type(exc).__name__}: {first})")
            return None
        kept: list[Lesson] = []
        for lesson in found:
            hits = lint_text_against_rejected_claims(lesson.text, self.claims)
            if hits:
                dropped.append(f"lesson {lesson.id}: matches rejected claims {hits}")
                continue
            kept.append(lesson)
        kept = kept[:MAX_LESSONS_IN_CONTEXT]
        if not kept:
            return None
        text = "Offline-confirmed lessons (scoped; evidence on file):\n" + "\n".join(render_lesson(l) for l in kept)
        return KnowledgeModule(kind=ModuleKind.LESSONS, title="lessons", text=text, refs=tuple(l.id for l in kept))

    def _facts(self, wanted: Sequence[str], budget: int, dropped: list[str]) -> KnowledgeModule | None:
        header = "Version-pinned facts (1.16.1; value to use, status):"
        lines: list[str] = []
        refs: list[str] = []
        for fid in wanted:
            if fid not in self.facts:
                dropped.append(f"fact {fid}: unknown id")
                continue
            if self.facts.effective_status(fid) is FactStatus.REJECTED:
                dropped.append(f"fact {fid}: rejected")
                continue
            if len(refs) >= self.max_fact_snippets:
                dropped.append(f"fact {fid}: over the {self.max_fact_snippets}-snippet limit")
                continue
            line = render_fact(self.facts, fid)
            if estimate_tokens("\n".join([header, *lines, line])) > max(0, budget):
                dropped.append(f"fact {fid}: over the token budget")
                continue
            lines.append(line)
            refs.append(fid)
        if not lines:
            return None
        return KnowledgeModule(kind=ModuleKind.FACTS, title="facts", text="\n".join([header, *lines]), refs=tuple(refs))


__all__ = [
    "DEFAULT_KNOWLEDGE_BUDGET",
    "KnowledgeModule",
    "KnowledgeRetriever",
    "ModuleKind",
    "PHASE_CARD_MAX_TOKENS",
    "Retrieval",
    "render_fact",
    "render_lesson",
]
