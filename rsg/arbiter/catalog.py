"""Safety-skill names derived from the frozen core catalogs (never hand-copied lists).

The coded scheduler's safety tier and the text state's "safety" markers need to know
which offered skills are protective. The names come from core data:

* ``alarms.yaml``: every realtime-tier reflex action (``reflex.*``);
* ``invariants.yaml``: every skill named in an ``on_violation`` action
  (``survival.bank_or_retrieve``, ``survival.eat`` ...);
* ``phases.yaml``: every fallback of kind ``skill`` whose target is in the ``survival``
  namespace (``survival.sleep_or_seal_in``, ``survival.break_line_of_sight`` ...).

The alarm-response set (:func:`alarm_response_skills`) adds the threat response and the fights
it hands on to the reflexes: after an alarm these are the options the arbiters put first.
"""

import re
from functools import lru_cache

from rsg.core.catalogs import load_alarms, load_invariants, load_phase_table
from rsg.core.knowledge import FallbackKind

_SKILL_IN_TEXT = re.compile(r"\b((?:survival|reflex|endgame|nether|overworld|portal)\.[a-z0-9_]+(?:\.[a-z0-9_]+)*)\b")


@lru_cache(maxsize=1)
def reflex_actions() -> frozenset[str]:
    """Realtime-tier reflex skills named by the alarm table."""
    return frozenset(a.realtime_tier_action for a in load_alarms().alarms)


THREAT_RESPONSE_SKILLS: frozenset[str] = frozenset({"survival.threat_response", "survival.fight_threat", "survival.pillar_fight"})
"""The hostile-subtitle alarms' advisory skill and the fights it hands on (supervisor ``alarm_advisories``)."""


@lru_cache(maxsize=1)
def alarm_response_skills() -> frozenset[str]:
    """Skills offered because an alarm fired: the reflexes and the threat-response skills."""
    return reflex_actions() | THREAT_RESPONSE_SKILLS


@lru_cache(maxsize=1)
def attack_subtitle_keys() -> frozenset[str]:
    """Subtitle keys (stem form) of the attack-severity hostile alarms (a mob acting on the player)."""
    out: set[str] = set()
    for a in load_alarms().alarms:
        p = a.trigger.params
        if a.trigger.kind == "subtitle" and p.get("severity") == "attack":
            key = str(p["key"])
            out.add(key[len("subtitles.") :] if key.startswith("subtitles.") else key)
            out.update(str(e) for e in p.get("events") or ())
    return frozenset(out)


NEUTRAL_MOB_CLASSES: frozenset[str] = frozenset({"piglin", "zombified_piglin", "enderman"})
"""Mob classes that threaten only when provoked (a detection tagged ``aggro``)."""


@lru_cache(maxsize=1)
def hostile_mob_classes() -> frozenset[str]:
    """Mob classes the alarm table watches (its subtitle alarms' ``mob_class``)."""
    return frozenset(str(a.trigger.params["mob_class"]) for a in load_alarms().alarms if a.trigger.kind == "subtitle" and a.trigger.params.get("mob_class"))


@lru_cache(maxsize=1)
def hostile_subtitle_keys() -> frozenset[str]:
    """Subtitle keys (stem form) and sound events of every hostile-mob alarm (attack and presence)."""
    out: set[str] = set()
    for a in load_alarms().alarms:
        p = a.trigger.params
        if a.trigger.kind == "subtitle" and p.get("mob_class"):
            out.add(str(p["key"]).removeprefix("subtitles."))
            out.update(str(e) for e in p.get("events") or ())
    return frozenset(out)


@lru_cache(maxsize=1)
def invariant_actions() -> frozenset[str]:
    """Skills named in the invariants' ``on_violation`` actions."""
    names: set[str] = set()
    for inv in load_invariants():
        names.update(m.group(1).rstrip(".") for m in _SKILL_IN_TEXT.finditer(inv.on_violation))
    return frozenset(names)


@lru_cache(maxsize=1)
def survival_fallbacks() -> frozenset[str]:
    """Scripted survival fallbacks bound to deadlines in the phase table."""
    table = load_phase_table()
    return frozenset(f.target for f in table.fallbacks if f.kind is FallbackKind.SKILL and f.target.startswith("survival."))


@lru_cache(maxsize=1)
def safety_skills() -> frozenset[str]:
    """Every protective skill name the core catalogs know (survival invariants, fallbacks, reflexes)."""
    protective = {n for n in invariant_actions() if n.startswith("survival.")}
    return frozenset(protective | survival_fallbacks() | reflex_actions())


HEALING_OR_SHELTER_SKILLS: frozenset[str] = frozenset(
    {
        "survival.eat",
        "survival.seal_and_eat",
        "survival.seal_in",
        "survival.sleep_or_seal_in",
        "survival.break_line_of_sight",
        "survival.reinforce_shelter",
        "reflex.retreat_and_eat",
        "reflex.break_line_of_sight",
        "survival.threat_response",
    }
)
"""Skills that restore health or break contact with a threat (a design policy, not a catalog copy).

The wider :func:`safety_skills` set also holds long trips that never heal
(``survival.set_respawn``, ``survival.bank_objectives``, ``survival.bank_or_retrieve``,
``survival.place_spare_kit``, ``survival.death_recovery``) and situational reflexes
(``reflex.water_bucket_save``, ``reflex.lava_ledge_guard``). Those must neither answer a
low-health trigger nor be exempt from the low-health abort."""


def healing_or_shelter_skills() -> frozenset[str]:
    """The skills a low-health response may choose and that are exempt from the health abort."""
    return HEALING_OR_SHELTER_SKILLS
