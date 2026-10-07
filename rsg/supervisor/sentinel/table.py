"""The sentinel's reflex table: threat -> coded first aid (existing skills only), in order.

Every row names skills that already exist and are registered by the runner
(``rsg.motor.reflexes`` and ``rsg.skills.survival``); the sentinel adds no motor code. A row
is tried candidate by candidate: a candidate that is not registered, or whose precondition
fails on the frame, is skipped; one that ends SUCCEEDED / PARTIAL stops the row; one that
reports "no threat" marks the episode a false alarm and stops the row; any other failure
moves on to the next candidate.

"Must not make things worse" rules, enforced here (tested in tests/supervisor/test_sentinel.py):

* a retreat-based first aid (``reflex.retreat_and_eat``) is never chosen while lava is within
  ``lava_safe_blocks`` (the lava rows themselves use ``reflex.lava_ledge_guard``, whose
  retreat is computed *away from* the lava cells and checks every heading before stepping);
* no row ever names a skill that attacks (no ``survival.fight_threat`` / ``pillar_fight``):
  piglin and hoglin aggro runs ``survival.threat_response`` with ``forbid_fight=True`` (its
  table walls off and waits; never hits a piglin), and in the Nether every threat-response
  call gets ``forbid_fight=True``;
* the water clutch is not tried in the Nether (water evaporates) or without a water bucket
  when the hotbar was read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from rsg.core.units import Dimension
from rsg.core.worldview import WorldView
from rsg.gates.policy import danger_value

from .signals import Threat, lava_within

__all__ = [
    "ATTACKING_SKILLS",
    "FALSE_ALARM_REASONS",
    "FIRST_AID",
    "Aid",
    "AidContext",
    "FirstAidRow",
    "candidates",
    "table_summary",
]

ATTACKING_SKILLS: frozenset[str] = frozenset({"survival.fight_threat", "survival.pillar_fight"})
FALSE_ALARM_REASONS: frozenset[str] = frozenset({"reflex.no_threat", "survival.no_threat", "survival.not_needed"})
WATER_BUCKET = "minecraft:water_bucket"


@dataclass(frozen=True)
class AidContext:
    """What a precondition or a params builder may look at."""

    view: WorldView
    tier_pause: bool
    lava_safe_blocks: float
    signal: Any = None  # the Signal that fired (its AlarmHit for subtitle threats)


@dataclass(frozen=True)
class Aid:
    skill: str
    params: Callable[[AidContext], dict[str, Any]] = field(default=lambda c: {})
    when: Callable[[AidContext], bool] = field(default=lambda c: True)
    why_not: str = ""  # shown in the response record when ``when`` refuses


@dataclass(frozen=True)
class FirstAidRow:
    threat: Threat
    aids: tuple[Aid, ...]
    summary: str


def _dimension(view: WorldView) -> Any:
    f3 = danger_value(view.f3)
    d = None if f3 is None else f3.dimension
    if d is None:
        d = danger_value(view.dimension)
    return d


def _water_possible(c: AidContext) -> bool:
    if _dimension(c.view) is Dimension.NETHER:
        return False
    hud = danger_value(c.view.hud)
    if hud is None or not hud.hotbar:
        return True  # unread hotbar: the reflex checks it itself and fails fast (reflex.no_water)
    if any(getattr(sl.state, "value", sl.state) == "unknown" for sl in hud.hotbar):
        return True
    return any(sl.stack is not None and sl.stack.item == WATER_BUCKET for sl in hud.hotbar)


def _no_lava_near(c: AidContext) -> bool:
    return not lava_within(c.view, c.lava_safe_blocks)


def _threat_params(c: AidContext, *, forbid_fight: bool) -> dict[str, Any]:
    from ..threats import cue_from_hit  # local: the threat module imports the alarm watchdog

    hit = getattr(c.signal, "hit", None)
    cues = [cue_from_hit(hit, c.view)] if hit is not None else []
    nether = _dimension(c.view) is Dimension.NETHER
    return {"cues": cues, "mode": "pause" if c.tier_pause else "realtime", "forbid_fight": bool(forbid_fight or nether)}


FIRST_AID: dict[Threat, FirstAidRow] = {
    Threat.FALL: FirstAidRow(
        Threat.FALL,
        (Aid("reflex.water_bucket_save", when=_water_possible, why_not="no water bucket in the hotbar, or the Nether"),),
        "water clutch on the landing block if possible; otherwise keys released and brace",
    ),
    Threat.LAVA_IN: FirstAidRow(
        Threat.LAVA_IN,
        (Aid("reflex.lava_ledge_guard"), Aid("reflex.extinguish")),
        "back out of the lava away from the lava cells, then put the fire out",
    ),
    Threat.LAVA_BELOW: FirstAidRow(
        Threat.LAVA_BELOW,
        (Aid("reflex.lava_ledge_guard"),),
        "stop, sneak, step away from the lava cells (headings checked before each step)",
    ),
    Threat.LAVA_AHEAD: FirstAidRow(
        Threat.LAVA_AHEAD,
        (Aid("reflex.lava_ledge_guard"),),
        "stop, sneak, back off to the lava margin",
    ),
    Threat.FIRE: FirstAidRow(
        Threat.FIRE,
        (Aid("reflex.extinguish"),),
        "water at the feet (not in the Nether), fire resistance, or step off the fire",
    ),
    Threat.FIREBALL: FirstAidRow(
        Threat.FIREBALL,
        (Aid("reflex.break_line_of_sight"),),
        "wall off toward the shooter, else back out of its view",
    ),
    Threat.AGGRO: FirstAidRow(
        Threat.AGGRO,
        (
            Aid("survival.threat_response", params=lambda c: _threat_params(c, forbid_fight=True)),
            Aid("reflex.retreat_and_eat", when=_no_lava_near, why_not="lava within the safe distance: no blind retreat"),
        ),
        "wall off and wait the anger out (never hit), else retreat",
    ),
    Threat.LOW_HEALTH: FirstAidRow(
        Threat.LOW_HEALTH,
        (
            Aid("survival.seal_and_eat"),
            Aid("reflex.retreat_and_eat", when=_no_lava_near, why_not="lava within the safe distance: no blind retreat"),
        ),
        "seal in and eat, else back away and eat",
    ),
}
"""Danger threats only; the need-for-thought threats have no first aid (release, freeze, note)."""


def candidates(threat: Threat, ctx: AidContext, registered: Callable[[str], bool]) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    """The (skill, params) first aids to try for ``threat`` on this frame, and why others were skipped."""
    row = FIRST_AID.get(threat)
    if row is None:
        return [], []
    out: list[tuple[str, dict[str, Any]]] = []
    skipped: list[str] = []
    for a in row.aids:
        if a.skill in ATTACKING_SKILLS:  # never: the table is data, guard it anyway
            skipped.append(f"{a.skill}: attacks")
            continue
        if not registered(a.skill):
            skipped.append(f"{a.skill}: not registered")
            continue
        try:
            ok = a.when(ctx)
        except Exception as exc:  # noqa: BLE001 - a broken precondition skips the aid, never the response
            skipped.append(f"{a.skill}: precondition error {exc!r}"[:120])
            continue
        if not ok:
            skipped.append(f"{a.skill}: {a.why_not or 'precondition'}")
            continue
        out.append((a.skill, dict(a.params(ctx))))
    return out, skipped


def table_summary() -> Mapping[str, str]:
    return {t.value: f"{' > '.join(a.skill for a in r.aids)}: {r.summary}" for t, r in FIRST_AID.items()}
