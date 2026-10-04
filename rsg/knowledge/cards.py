"""The nine phase cards: short flowchart procedures loaded when the supervisor detects a phase.

Each ``data/cards/<phase_id>.yaml`` holds one :class:`rsg.core.knowledge.PhaseCard` (entry,
steps, exit, fallbacks, allowed skills, deadline ids) plus what the core card does not
carry: the route-id to candidate-skill mapping the supervisor and option generator use,
the fact ids whose snippets travel with the card, and the sources the card paraphrases.

Cards are written in our own words from the safe-completion playbook (the authority for the
pause tier). The lint enforces, per card:

* the core schema and the ``PHASE_CARD_MAX_TOKENS`` budget, for the card alone and for the
  rendered module (card + routes + skills) that the strategist actually reads;
* ``deadline_ids`` equal the phase's deadlines in ``phases.yaml``;
* every skill-kind fallback of those deadlines is an allowed skill, and every route the
  phase's deadlines switch to (or time) has a route entry whose skills are allowed;
* skill names are namespaced in the module namespaces of docs/MODULES.md;
* referenced fact ids exist in the fact base;
* zero ``lint_text_against_rejected_claims`` hits over the rendered module.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from rsg.core.knowledge import (
    PHASE_CARD_MAX_TOKENS,
    FactBase,
    FallbackKind,
    PhaseCard,
    PhaseId,
    PhaseTable,
    RejectedClaim,
    estimate_tokens,
    lint_text_against_rejected_claims,
    load_phase_table,
    load_rejected_claims,
)
from rsg.core.skill import SKILL_NAME_RE
from rsg.core.version import GAME_VERSION

from .facts import LintReport, cards_dir

SKILL_NAMESPACES: frozenset[str] = frozenset({"motor", "reflex", "survival", "overworld", "portal", "nether", "endgame"})
"""Skill namespaces from docs/MODULES.md (Names are contracts)."""

FORBIDDEN_SKILL_PATTERNS: tuple[str, ...] = (r"sword", r"pearl_travel", r"pearl_to_island", r"one_cycle", r"zero_cycle")
"""Skill-name fragments a safe-route card may never offer (gates remove them anyway)."""

ROUTE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+$")


class CardLintError(ValueError):
    """A phase card file violates the card contract."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__("phase card lint failed:\n  - " + "\n  - ".join(self.problems))


class CardFile(BaseModel):
    """One ``data/cards/<phase>.yaml`` document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    authority: str
    sources: tuple[str, ...] = Field(default=(), description="URLs / report sections the card paraphrases")
    card: PhaseCard
    routes: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    fact_ids: tuple[str, ...] = ()

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != GAME_VERSION:
            raise ValueError(f"card files are pinned to {GAME_VERSION}")
        return v

    def render_module(self) -> str:
        """What the strategist reads: the card, then the routes and the allowed skills."""
        lines = [self.card.render()]
        if self.routes:
            lines.append("ROUTES:")
            lines += [f"  {rid}: {', '.join(skills)}" for rid, skills in sorted(self.routes.items())]
        if self.card.allowed_skills:
            lines.append("SKILLS: " + ", ".join(self.card.allowed_skills))
        return "\n".join(lines)


class CardDeck:
    """All nine cards, keyed by phase."""

    def __init__(self, cards: Mapping[PhaseId, CardFile]) -> None:
        self._cards = dict(cards)

    def __contains__(self, phase: object) -> bool:
        try:
            return PhaseId(str(phase)) in self._cards
        except ValueError:
            return False

    def phases(self) -> list[PhaseId]:
        return [p for p in PhaseId if p in self._cards]

    def file(self, phase: PhaseId | str) -> CardFile:
        return self._cards[PhaseId(phase)]

    def card(self, phase: PhaseId | str) -> PhaseCard:
        return self.file(phase).card

    def render(self, phase: PhaseId | str) -> str:
        return self.file(phase).render_module()

    def allowed_skills(self, phase: PhaseId | str) -> tuple[str, ...]:
        return self.card(phase).allowed_skills

    def routes(self, phase: PhaseId | str) -> dict[str, tuple[str, ...]]:
        return dict(self.file(phase).routes)

    def route_skills(self, route_id: str) -> tuple[str, ...]:
        """Candidate skills for a supervisor route id (searched over every card)."""
        for p in self.phases():
            r = self._cards[p].routes.get(route_id)
            if r is not None:
                return r
        raise KeyError(f"route {route_id!r} is not on any phase card")

    def all_routes(self) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        for p in self.phases():
            out.update(self._cards[p].routes)
        return out

    def fact_ids(self, phase: PhaseId | str) -> tuple[str, ...]:
        return self.file(phase).fact_ids

    def skill_names(self) -> set[str]:
        names: set[str] = set()
        for f in self._cards.values():
            names |= set(f.card.allowed_skills)
            for skills in f.routes.values():
                names |= set(skills)
        return names

    def unknown_skills(self, registered: Iterable[str]) -> dict[str, list[str]]:
        """Card skills missing from a skill registry, per phase (the runner checks this at startup)."""
        known = set(registered)
        out: dict[str, list[str]] = {}
        for p in self.phases():
            f = self._cards[p]
            names = set(f.card.allowed_skills) | {s for v in f.routes.values() for s in v}
            missing = sorted(names - known)
            if missing:
                out[p.value] = missing
        return out


def _read_card(path: Path) -> CardFile:
    return CardFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def lint_card_file(
    cf: CardFile,
    table: PhaseTable,
    *,
    facts: FactBase | None = None,
    claims: Sequence[RejectedClaim] | None = None,
    filename: str = "",
) -> list[str]:
    """Contract problems of one parsed card (empty list = clean)."""
    name = filename or f"{cf.card.phase_id.value}.yaml"
    probs: list[str] = []
    card = cf.card
    spec = table.phase(card.phase_id)
    module = cf.render_module()
    tokens = estimate_tokens(module)
    if tokens > PHASE_CARD_MAX_TOKENS:
        probs.append(f"{name}: rendered module ~{tokens} tokens exceeds {PHASE_CARD_MAX_TOKENS}")
    expected_deadlines = {d.id for d in spec.deadlines}
    if set(card.deadline_ids) != expected_deadlines:
        probs.append(f"{name}: deadline_ids {sorted(card.deadline_ids)} != phases.yaml {sorted(expected_deadlines)}")
    allowed = set(card.allowed_skills)
    if len(allowed) != len(card.allowed_skills):
        probs.append(f"{name}: duplicate allowed skills")
    for s in card.allowed_skills:
        ns_ = s.split(".", 1)[0]
        if not SKILL_NAME_RE.match(s) or ns_ not in SKILL_NAMESPACES:
            probs.append(f"{name}: skill {s!r} is not in a module namespace {sorted(SKILL_NAMESPACES)}")
        if any(re.search(p, s) for p in FORBIDDEN_SKILL_PATTERNS):
            probs.append(f"{name}: skill {s!r} is never offered on the safe route")
    needed_routes: set[str] = set()
    for d in spec.deadlines:
        fb = table.fallback(d.fallback)
        if fb.kind is FallbackKind.SKILL and fb.target not in allowed:
            probs.append(f"{name}: fallback skill {fb.target} (deadline {d.id}) is not an allowed skill")
        if fb.kind is FallbackKind.ROUTE_SWITCH:
            needed_routes.add(fb.target)
        if d.route:
            needed_routes.add(d.route)
    for r in sorted(needed_routes - set(cf.routes)):
        probs.append(f"{name}: route {r} (used by phases.yaml) has no skill mapping")
    for rid, skills in cf.routes.items():
        if not ROUTE_ID_RE.match(rid):
            probs.append(f"{name}: route id {rid!r} must be namespaced lower_snake")
        if not skills:
            probs.append(f"{name}: route {rid} lists no skills")
        for s in skills:
            if s not in allowed:
                probs.append(f"{name}: route {rid} skill {s} is not in allowed_skills")
    if facts is not None:
        for fid in cf.fact_ids:
            if fid not in facts:
                probs.append(f"{name}: unknown fact id {fid}")
    hits = lint_text_against_rejected_claims(module + "\n" + "\n".join(cf.sources), claims)
    if hits:
        probs.append(f"{name}: matches rejected claims {hits}")
    return probs


def lint_cards(
    directory: Path | str | None = None,
    *,
    facts: FactBase | None = None,
    table: PhaseTable | None = None,
    claims: Sequence[RejectedClaim] | None = None,
) -> LintReport:
    """Lint every card file in ``directory`` (default ``data/cards``); all nine phases must be present."""
    d = Path(directory) if directory is not None else cards_dir()
    rep = LintReport()
    table = table or load_phase_table()
    claims = list(claims) if claims is not None else load_rejected_claims()
    seen: set[PhaseId] = set()
    for path in sorted(d.glob("*.yaml")) if d.is_dir() else []:
        rep.files_checked += 1
        try:
            cf = _read_card(path)
        except (ValidationError, yaml.YAMLError, OSError) as exc:
            rep.problems.append(f"{path.name}: {exc}")
            continue
        if path.stem != cf.card.phase_id.value:
            rep.problems.append(f"{path.name}: file name must be {cf.card.phase_id.value}.yaml")
        if cf.card.phase_id in seen:
            rep.problems.append(f"{path.name}: second card for {cf.card.phase_id.value}")
        seen.add(cf.card.phase_id)
        rep.problems += lint_card_file(cf, table, facts=facts, claims=claims, filename=path.name)
    for p in PhaseId:
        if p not in seen:
            rep.problems.append(f"missing card for phase {p.value}")
    return rep


def load_cards(
    directory: Path | str | None = None,
    *,
    facts: FactBase | None = None,
    table: PhaseTable | None = None,
    strict: bool = True,
) -> CardDeck:
    """Load the deck. ``strict`` (default) raises :class:`CardLintError` on any lint problem."""
    d = Path(directory) if directory is not None else cards_dir()
    if strict:
        rep = lint_cards(d, facts=facts, table=table)
        if not rep.ok:
            raise CardLintError(rep.problems)
    cards: dict[PhaseId, CardFile] = {}
    for path in sorted(d.glob("*.yaml")) if d.is_dir() else []:
        cf = _read_card(path)
        cards[cf.card.phase_id] = cf
    return CardDeck(cards)
