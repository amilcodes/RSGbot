"""The run's skill registry and the start-up integration checks.

:func:`build_skill_registry` registers every skill module (``rsg.motor`` with its reflexes,
``rsg.skills.survival``, ``rsg.skills.overworld`` with the ``portal.*`` set piece,
``rsg.skills.nether`` and ``rsg.skills.endgame``). The learned motor policy
(``motor.policy_run``, Track B) is registered only in the realtime tier and only when the
caller hands in a built policy; nothing is registered for an unconfigured policy.

:func:`integration_problems` is what the runner checks before the first tick (acceptance
tests 3 and 4 of docs/MODULES.md M22):

* every skill, reflex and route id referenced in ``rsg/core/data`` resolves: phase-table
  fallback skills and route switches, invariant actions, gate exceptions, alarm reflexes;
* every phase-card skill (and card route skill) is registered and every route id the
  phase table switches to is on a card;
* every gate tag the catalog removes is declared by some registered skill, or has an entry in
  :data:`GATE_TAG_EXEMPTIONS`, an explicit per-tag table that names *where* the behaviour is
  refused for scripted skills (a motor primitive, or a scripted skill's own guard) or why only
  the Track B policy skill could produce it (``policy_only``; the policy skill declares those
  tags itself, and its :class:`~rsg.motor.policy.shield.ActionShield` applies only to policy
  actions, so the shield is never an argument for a scripted skill). Any other undeclared tag
  is vocabulary drift and refuses the start. :data:`KNOWN_GATE_TAG_GAPS` lists tags a scripted
  skill does produce without declaring (cross-module requests filed in docs/modules/runner.md):
  they are reported in the manifest notes and in :class:`IntegrationReport`, never hidden, and
  a test pins the set so a new gap fails. Catalog tags no *registered* skill declares are
  listed as ``unused_gate_tags`` (the gate removes nothing in this run).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Sequence

from rsg.core.catalogs import load_alarms, load_gate_catalog, load_invariants
from rsg.core.knowledge import FallbackKind, PhaseTable, load_phase_table
from rsg.core.skill import SkillRegistry

__all__ = [
    "GATE_TAG_EXEMPTIONS",
    "KNOWN_GATE_TAG_GAPS",
    "IntegrationReport",
    "TagExemption",
    "SKILL_NAMESPACES",
    "build_skill_registry",
    "integration_problems",
    "referenced_names",
]

SKILL_NAMESPACES: tuple[str, ...] = ("motor", "survival", "overworld", "nether", "endgame")
"""Skill modules the runner registers (``overworld`` brings ``portal``, ``motor`` brings ``reflex``)."""


@dataclass(frozen=True)
class TagExemption:
    """Why a catalog gate tag needs no declaring skill."""

    kind: Literal["primitive", "skill_guard", "policy_only"]
    where: str


GATE_TAG_EXEMPTIONS: dict[str, TagExemption] = {
    # refused inside a motor primitive, whoever calls it
    "sword": TagExemption("primitive", "motor.primitives.items.refuse_item, blocks.refuse_unsafe_place and the gui pick refuse holding, placing or picking a sword"),
    "break_block_underfoot": TagExemption("primitive", "motor.primitives.blocks.refuse_unsafe_break (motor.refused_underfoot)"),
    "break_block_overhead": TagExemption("primitive", "motor.primitives.blocks.refuse_unsafe_break (motor.refused_overhead)"),
    "dig_down_1x1": TagExemption("primitive", "motor.primitives.blocks.refuse_unsafe_break: the block carrying the player is never broken, so no 1x1 shaft is dug"),
    "wear_pumpkin": TagExemption("primitive", "motor.primitives.items use refuses a held carved pumpkin (motor.refused_pumpkin)"),
    "place_flammable_near_lava": TagExemption("primitive", "motor.primitives.blocks.refuse_unsafe_place and the items use path refuse a flammable block near visible lava or with hazards unknown"),
    "look_horizon_move": TagExemption("primitive", "motor.primitives.move walks the End pitched down (end_walk_pitch_deg) and leaves the camera down"),
    "cross_open_lava_unwalled": TagExemption("primitive", "motor.primitives.move stops before lava ahead (motor.lava_ahead)"),
    "break_chest": TagExemption("primitive", "motor.primitives.blocks refuses breaking or opening a piglin-guarded block in the Nether (motor.refused_guarded_block)"),
    # refused by the scripted skill code that could otherwise do it
    "attack_piglin": TagExemption("skill_guard", "every scripted swing refuses a piglin near its line: survival.combat PROTECTED_PREFIXES, survival.threat_table REFUSED_TARGETS, nether.combat swing guard"),
    "melee_wither_skeleton": TagExemption("skill_guard", "survival.threat_table REFUSED_TARGETS; no scripted skill melees a wither skeleton"),
    "melee_crystal": TagExemption("skill_guard", "endgame.shoot_crystals / endgame.caged_crystal shoot crystals; no scripted skill attacks one"),
    "shelter_1x1": TagExemption("skill_guard", "survival.seal_in builds only the geometry gate.shelter.geometry allows (rsg.skills.survival.sealing)"),
    # behaviours no scripted skill performs; PolicySkill declares them itself when registered
    "boat_drop": TagExemption("policy_only", "no scripted skill drops in a boat"),
    "deflect_fireball": TagExemption("policy_only", "no scripted skill swings at a fireball"),
    "enter_treasure_room": TagExemption("policy_only", "no scripted bastion route enters the treasure room"),
    "jump_attack": TagExemption("policy_only", "scripted swings never jump (survival.combat, nether.combat, endgame.combat)"),
}
"""Per-tag reasons a catalog gate tag may go undeclared (see the module docstring)."""

KNOWN_GATE_TAG_GAPS: dict[str, str] = {
    "sprint": (
        "survival.threat_response bolt() (rsg/skills/survival/defence.py) sends KeyState(sprint=True) without declaring "
        "'sprint', so gate.edge.sneak_near_edge cannot withhold it; the bolt picks only hazard-free headings meanwhile "
        "(cross-module request in docs/modules/runner.md)"
    ),
}
"""Tags a registered scripted skill produces without declaring: reported, pinned by a test."""


def build_skill_registry(*, policy: Any = None, namespaces: Sequence[str] = SKILL_NAMESPACES) -> SkillRegistry:
    """A registry with every requested skill module registered (imports are local)."""
    reg = SkillRegistry()
    for ns in namespaces:
        if ns == "motor":
            from rsg.motor import register as register_motor

            register_motor(reg, policy=policy)
        elif ns == "survival":
            from rsg.skills.survival import register as register_survival

            register_survival(reg)
        elif ns == "overworld":
            from rsg.skills.overworld import register as register_overworld

            register_overworld(reg, with_portal=True)
        elif ns == "nether":
            from rsg.skills.nether import register as register_nether

            register_nether(reg)
        elif ns == "endgame":
            from rsg.skills.endgame import register as register_endgame

            register_endgame(reg)
        else:
            raise ValueError(f"unknown skill namespace {ns!r}")
    return reg


@dataclass(frozen=True)
class ReferencedNames:
    """Every skill and route name that the frozen core data refers to."""

    fallback_skills: frozenset[str]
    route_ids: frozenset[str]
    invariant_actions: frozenset[str]
    gate_exceptions: frozenset[str]
    reflexes: frozenset[str]

    @property
    def skills(self) -> frozenset[str]:
        return self.fallback_skills | self.invariant_actions | self.gate_exceptions | self.reflexes


def referenced_names(table: PhaseTable | None = None) -> ReferencedNames:
    """Collect the skill / route names referenced by ``rsg/core/data``."""
    from rsg.supervisor import INVARIANT_ACTIONS

    t = table or load_phase_table()
    fb_skills = frozenset(f.target for f in t.fallbacks if f.kind is FallbackKind.SKILL)
    routes = {f.target for f in t.fallbacks if f.kind is FallbackKind.ROUTE_SWITCH}
    for p in t.phases:
        for d in p.deadlines:
            if d.route:
                routes.add(d.route)
    inv_actions: set[str] = set()
    for spec in load_invariants():
        act = INVARIANT_ACTIONS.get(spec.id)
        if act is not None:
            inv_actions.update(act.skills)
    exceptions = frozenset(e for g in load_gate_catalog() for e in g.exceptions)
    reflexes = frozenset(a.realtime_tier_action for a in load_alarms().alarms)
    return ReferencedNames(fb_skills, frozenset(routes), frozenset(inv_actions), exceptions, reflexes)


@dataclass
class IntegrationReport:
    """What does not resolve; empty lists everywhere means the stack is consistent."""

    unresolved_skills: dict[str, list[str]] = field(default_factory=dict)  # source -> names
    unresolved_routes: list[str] = field(default_factory=list)
    card_unknown_skills: dict[str, list[str]] = field(default_factory=dict)  # phase -> names
    undeclared_gate_tags: list[str] = field(default_factory=list)  # vocabulary drift: an error
    unused_gate_tags: list[str] = field(default_factory=list)  # no registered skill declares it (information)
    exempt_gate_tags: dict[str, str] = field(default_factory=dict)  # tag -> where it is refused (information)
    gate_tag_gaps: dict[str, str] = field(default_factory=dict)  # tag -> the undeclaring skill (reported, cross-module)

    @property
    def ok(self) -> bool:
        return not (self.unresolved_skills or self.unresolved_routes or self.card_unknown_skills or self.undeclared_gate_tags)

    def problems(self) -> list[str]:
        out = [f"{src}: unregistered skill {n}" for src, names in sorted(self.unresolved_skills.items()) for n in names]
        out += [f"route id {r} is on no phase card" for r in self.unresolved_routes]
        out += [f"phase card {p}: unregistered skill {n}" for p, names in sorted(self.card_unknown_skills.items()) for n in names]
        out += [f"gate tag {t} is declared by no registered skill" for t in self.undeclared_gate_tags]
        return out

    def warnings(self) -> list[str]:
        """Known, non-blocking gaps (each has a cross-module request)."""
        return [f"gate tag {t} is produced but not declared: {why}" for t, why in sorted(self.gate_tag_gaps.items())]

    def summary(self) -> str:
        """One line for the run manifest's notes."""
        parts = [f"gate tags the run's skills never declare: {', '.join(self.unused_gate_tags) or 'none'}"]
        if self.gate_tag_gaps:
            parts.append(f"undeclared but produced (cross-module gaps): {', '.join(sorted(self.gate_tag_gaps))}")
        if not self.ok:
            parts.append(f"{len(self.problems())} integration problem(s)")
        return "; ".join(parts)


def integration_problems(registry: SkillRegistry, cards: Any, table: PhaseTable | None = None, *, extra_tag_exemptions: Mapping[str, str] | None = None) -> IntegrationReport:
    """Check the registry and the card deck against the frozen core data (see the module doc).

    ``extra_tag_exemptions`` (tag -> reason): exemptions of a test registry, e.g. the offline
    campaign's SimBody drivers that drop a real spec's tag to get past a documented gate
    deadlock; they are reported in ``exempt_gate_tags`` like the table's.
    """
    from rsg.gates import undeclared_gate_tags

    refs = referenced_names(table)
    names = set(registry.names())
    rep = IntegrationReport()
    for src, wanted in (
        ("phases.yaml fallback", refs.fallback_skills),
        ("invariants.yaml action", refs.invariant_actions),
        ("gates.yaml exception", refs.gate_exceptions),
        ("alarms.yaml reflex", refs.reflexes),
    ):
        missing = sorted(set(wanted) - names)
        if missing:
            rep.unresolved_skills[src] = missing
    card_routes = set(cards.all_routes())
    rep.unresolved_routes = sorted(refs.route_ids - card_routes)
    rep.card_unknown_skills = {str(k): sorted(v) for k, v in cards.unknown_skills(names).items() if v}
    unused = undeclared_gate_tags(registry.specs())
    rep.unused_gate_tags = sorted(unused)
    extra = dict(extra_tag_exemptions or {})
    rep.exempt_gate_tags = {t: f"{GATE_TAG_EXEMPTIONS[t].kind}: {GATE_TAG_EXEMPTIONS[t].where}" if t in GATE_TAG_EXEMPTIONS else f"run-specific: {extra[t]}" for t in sorted(unused) if t in GATE_TAG_EXEMPTIONS or t in extra}
    rep.gate_tag_gaps = {t: KNOWN_GATE_TAG_GAPS[t] for t in sorted(unused) if t in KNOWN_GATE_TAG_GAPS}
    rep.undeclared_gate_tags = sorted(unused - set(GATE_TAG_EXEMPTIONS) - set(KNOWN_GATE_TAG_GAPS) - set(extra))
    return rep


def registered_namespaces(names: Iterable[str]) -> set[str]:
    return {n.split(".", 1)[0] for n in names}
