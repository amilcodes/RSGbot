"""Reflex skills for the alarm table (``rsg/core/data/alarms.yaml``).

``ALARM_REFLEXES`` maps every alarm id to the reflex skill its realtime-tier action names;
:func:`reflex_for_alarm` resolves one, and :func:`register_reflexes` registers all eight
skills. The supervisor's AlarmWatchdog runs them under a REFLEX lease in the realtime tier;
the pause tier pauses instead and offers them as deliberate options.
"""

from __future__ import annotations

from rsg.core.catalogs import load_alarms
from rsg.core.ruleset import TimingTier
from rsg.core.skill import SkillRegistry

from .skills import REFLEX_NAMES, REFLEXES, Reflex, retreat

ALARM_REFLEXES: dict[str, str] = {a.id: a.realtime_tier_action for a in load_alarms().alarms}
"""alarm id -> reflex skill name (realtime tier)."""


def reflex_for_alarm(alarm_id: str, tier: TimingTier = TimingTier.REALTIME) -> str:
    """The action for an alarm in a tier: ``"pause"`` in the pause tier, else the reflex name."""
    alarm = load_alarms().get(alarm_id)
    return alarm.action_for(tier)


def get_reflex(name: str) -> Reflex:
    for r in REFLEXES:
        if r.spec.name == name:
            return r
    raise KeyError(name)


def register_reflexes(registry: SkillRegistry) -> list[str]:
    for r in REFLEXES:
        registry.register(r)
    return list(REFLEX_NAMES)


__all__ = ["ALARM_REFLEXES", "REFLEXES", "REFLEX_NAMES", "Reflex", "get_reflex", "reflex_for_alarm", "register_reflexes", "retreat"]
