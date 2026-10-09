"""Threat alarms in the executive: hostile subtitles and unseen hits become a threat-response advisory.

* :func:`advisory_skill` maps an alarm hit to the skill offered after it (``ExecutiveConfig.
  alarm_advisories``: every ``alarm.hostile.*`` and ``alarm.health_drop`` offer
  ``survival.threat_response``) when that skill is registered; otherwise the alarm's reflex is
  offered as before.
* :func:`cue_from_hit` turns a hit into the skill's cue (class, kind, severity, key, the
  subtitle arrow with the yaw it was read at, its age, the HUD health); every threat hit of one
  frame merges into one advisory (source id ``alarm.hostile``, so the queue refreshes it).
* :func:`absorbed_by_running` says whether a hit is already handled by a running threat skill (a
  class its cues, target or pillar cover; a classless damage hit); anything else (a creeper hiss
  during a zombie fight, a skeleton shooting during a zombie's threat response) is handled like
  any other alarm: pause, cancel, re-assess.
* :func:`explained_damage` names a non-mob cause of a classless health drop (fire, lava, a fall,
  poison, wither, starvation): such a drop is not a threat alarm.
* :class:`ThreatFollowUps` listens for the skill's ``survival.threat_assessed`` events (by kind:
  the supervisor imports nothing from the skills): a follow-up skill (a fight) is queued as an
  advisory whose ``on_blocked`` is the fallback (a forced seal), and a resolved threat opens a
  quiet window (presence lines only, while the player stays near) for its classes on the watchdog.
"""

from __future__ import annotations

import fnmatch
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping

from rsg.core.bodylock import Priority
from rsg.core.catalogs import load_alarms
from rsg.core.events import Event, EventBus
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.policy import danger_value

from .actions import ActionQueue, ActionSource, ForcedAction
from .alarms import QUIET_SEVERITIES, AlarmHit, AlarmWatchdog
from .config import AlarmConfig, ExecutiveConfig
from .events import AlarmSuppressed, ThreatAdvisoryQueued

__all__ = [
    "THREAT_ASSESSED_KIND",
    "THREAT_SOURCE_ID",
    "FOLLOW_UP_SOURCE_ID",
    "ThreatFollowUps",
    "absorbed_by_running",
    "absorbing_follow_up",
    "advisory_skill",
    "covered_classes",
    "cue_from_hit",
    "explained_damage",
    "hostile_classes",
    "hostile_subtitle_keys",
    "matches",
    "threat_perceived",
]

THREAT_ASSESSED_KIND = "survival.threat_assessed"
THREAT_SOURCE_ID = "alarm.hostile"
FOLLOW_UP_SOURCE_ID = "threat.follow_up"


def matches(name: str, globs: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, g) for g in globs)


def advisory_skill(hit: AlarmHit, config: ExecutiveConfig, registered: Callable[[str], bool]) -> str | None:
    """The skill offered after ``hit`` instead of its reflex (None: offer the reflex)."""
    for glob, skill in config.alarm_advisories.items():
        if fnmatch.fnmatchcase(hit.alarm_id, glob) and registered(skill):
            return skill
    return None


def cue_from_hit(hit: AlarmHit, view: WorldView) -> dict[str, Any]:
    """The threat cue a hit gives (JSON-friendly: it travels as skill params)."""
    hud = danger_value(view.hud)
    sub = hit.subtitle
    cue: dict[str, Any] = {
        "alarm_id": hit.alarm_id,
        "mob_class": hit.mob_class,
        "threat_kind": hit.params.get("threat_kind"),
        "severity": hit.severity or ("damage" if hit.alarm.trigger.kind in ("health_drop", "health_below") else None),
        "key": None if sub is None else sub.key,
        "arrow": "none" if sub is None else sub.direction.value,
        "yaw": hit.facing_yaw,
        "pitch": hit.facing_pitch,
        "age_s": None if sub is None else sub.age_s,
        "health": None if hud is None else hud.health,
        "tick": hit.tick,
    }
    return {k: v for k, v in cue.items() if v is not None}


ZOMBIE_LIKE = frozenset({"zombie", "husk", "zombie_villager", "drowned"})


PILLAR_DEFAULT = ZOMBIE_LIKE
THREAT_RESPONSE = "survival.threat_response"
FIGHT_SKILLS = frozenset({"survival.fight_threat"})
PILLAR_SKILLS = frozenset({"survival.pillar_fight"})
CREEPER = "creeper"
DAMAGE_KINDS = frozenset({"health_drop", "health_below"})


def _classes_of(params: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    t = params.get("target_cls")
    if t:
        out.add(str(t))
    out.update(str(c) for c in params.get("classes") or ())
    for c in params.get("cues") or ():
        m = c.get("mob_class") if isinstance(c, Mapping) else getattr(c, "mob_class", None)
        if m:
            out.add(str(m))
    return out


def follow_up_classes(action: ForcedAction) -> frozenset[str]:
    """The mob classes a queued follow-up deals with (its ``target_cls`` or ``classes`` params);
    zombie-like classes go together (a zombie and a husk side by side are one fight)."""
    out = _classes_of(action.params)
    if out & ZOMBIE_LIKE:
        out |= ZOMBIE_LIKE
    return frozenset(out)


def covered_classes(skill: str, params: Mapping[str, Any]) -> tuple[frozenset[str], bool]:
    """(mob classes a running threat skill deals with, whether it searches for an unknown source).

    The threat response covers its cues' classes (a classless damage cue: it is looking for whatever
    hit, so it also takes presence lines and sightings of any class); a fight its target; a pillar its
    classes (zombie-like by default). Zombie-like classes go together."""
    out = _classes_of(params)
    unknown = False
    if skill == THREAT_RESPONSE:
        cues = list(params.get("cues") or ())
        unknown = not cues or any(not (c.get("mob_class") if isinstance(c, Mapping) else getattr(c, "mob_class", None)) for c in cues)
    elif skill in PILLAR_SKILLS and not out:
        out = set(PILLAR_DEFAULT)
    if out & ZOMBIE_LIKE:
        out |= ZOMBIE_LIKE
    return frozenset(out), unknown


def absorbed_by_running(skill: str, params: Mapping[str, Any], hit: AlarmHit) -> bool:
    """Is ``hit`` already handled by the running threat skill ``skill`` (called with ``params``)?

    * a classless damage hit (a hit, a health drop, low health): yes, every threat skill watches the
      health (a fight aborts at the retreat threshold, the response seals);
    * a creeper: only by a threat response that already has a creeper cue (never by a fight or a pillar);
    * another class: when the skill covers it; a threat response searching for an unknown attacker
      also takes presence lines and sightings (not attack lines) of any class."""
    c = hit.mob_class
    if c is None:
        return hit.alarm.trigger.kind in DAMAGE_KINDS
    classes, unknown = covered_classes(skill, params)
    if c == CREEPER:
        return skill == THREAT_RESPONSE and CREEPER in classes
    if c in classes:
        return True
    return skill == THREAT_RESPONSE and unknown and hit.severity in QUIET_SEVERITIES


def absorbing_follow_up(pending: Iterable[ForcedAction], hits: Iterable[AlarmHit], tick: int, hold_s: float) -> ForcedAction | None:
    """A threat follow-up queued less than ``hold_s`` ago that covers every hit (same class, or a
    classless hit or health drop): those hits are what it was decided on. Low health
    (``health_below``) and a creeper are never absorbed: they change the decision. None: queue as usual."""
    if hold_s <= 0:
        return None
    fu = next((a for a in pending if a.source is ActionSource.ALARM and a.source_id == FOLLOW_UP_SOURCE_ID), None)
    if fu is None or fu.created_tick is None or not 0 <= tick - fu.created_tick <= hold_s * TICKS_PER_SECOND:
        return None
    classes = follow_up_classes(fu)
    for h in hits:
        c = h.mob_class
        if c is None and h.alarm.trigger.kind == "health_below":
            return None
        if c == CREEPER or (c is not None and c not in classes):
            return None
    return fu


def explained_damage(view: WorldView, watchdog: AlarmWatchdog, *, landing_s: float) -> str | None:
    """A non-mob cause of a classless health drop on ``view``: fire or lava (overlay), a recent landing
    after a fall, poison or wither (effect icons), an empty hunger bar (starvation). None: unexplained
    (a mob, until shown otherwise)."""
    hud = danger_value(view.hud)
    if hud is not None:
        if hud.on_fire or hud.in_lava_overlay:
            return "fire or lava"
        for e in hud.effects or ():
            name = str(getattr(e, "effect", "")).lower()
            if name.endswith("poison") or name.endswith("wither"):
                return f"effect {name}"
        if hud.hunger is not None and hud.hunger <= 0:
            return "starvation"
    landed = watchdog.last_landing
    tick = view.clock.igt_ticks
    if landed is not None and 0 <= tick - landed[0] <= landing_s * TICKS_PER_SECOND and landed[1] > 3.0:
        return f"landed after {landed[1]:.1f} blocks"
    falling = getattr(watchdog, "descent_blocks", None)
    drop = falling() if callable(falling) else 0.0
    if drop > 3.0:
        return f"landing after {drop:.1f} blocks"
    return None


NEUTRAL_CLASSES = frozenset({"piglin", "zombified_piglin", "enderman"})
"""Mob classes that are a threat only when provoked (a detection tagged ``aggro``)."""
FRESH_SUBTITLE_S = 3.0  # a hostile subtitle line at most this old is a mob that is here now


@lru_cache(maxsize=1)
def hostile_classes() -> frozenset[str]:
    """Mob classes the alarm table watches (its subtitle alarms' ``mob_class``)."""
    return frozenset(str(a.trigger.params["mob_class"]) for a in load_alarms().alarms if a.trigger.kind == "subtitle" and a.trigger.params.get("mob_class"))


@lru_cache(maxsize=1)
def hostile_subtitle_keys() -> frozenset[str]:
    """Subtitle keys (stem form) and sound events of the hostile-mob alarms (any severity)."""
    out: set[str] = set()
    for a in load_alarms().alarms:
        p = a.trigger.params
        if a.trigger.kind == "subtitle" and p.get("mob_class"):
            key = str(p["key"])
            out.add(key.removeprefix("subtitles."))
            out.update(str(e) for e in p.get("events") or ())
    return frozenset(out)


def threat_perceived(view: WorldView, hits: Iterable[AlarmHit], watchdog: AlarmWatchdog, *, landing_s: float) -> str | None:
    """What says a mob threatens the player now, or None: a hostile-mob alarm in ``hits``, a hostile detection in
    view (a neutral class only when tagged ``aggro``), a fresh hostile subtitle line, or a health drop that no fall,
    fire, lava, poison or starvation explains. Low health alone is not a threat (safety cuts 2026-10-09: the forced
    back-away ran 12 times in 24 S1 attempts and each ended ``reflex.no_threat``)."""
    hits = list(hits)
    for h in hits:
        if h.mob_class:
            return f"hostile {h.mob_class} ({h.alarm_id})"
    dets = view.detections.value_or_none() if view.detections.known else None
    for d in dets or ():
        cls = str(d.cls)
        if not cls.startswith("entity.minecraft."):
            continue
        name = cls.removeprefix("entity.minecraft.").split(".", 1)[0]
        if name in hostile_classes() and (name not in NEUTRAL_CLASSES or "aggro" in (d.tags or ())):
            return f"{name} in view"
    subs = view.subtitles.value_or_none() if view.subtitles.known else None
    keys = hostile_subtitle_keys()
    for sub in subs or ():
        k = (sub.key or "").removeprefix("subtitles.")
        if k in keys and (sub.age_s is None or sub.age_s <= FRESH_SUBTITLE_S):
            return f"heard {k}"
    for h in hits:
        if h.alarm.trigger.kind == "health_drop" and explained_damage(view, watchdog, landing_s=landing_s) is None:
            return f"unexplained damage ({h.detail})"
    return None


def merge_cues(old: Iterable[Mapping[str, Any]], new: Iterable[Mapping[str, Any]], limit: int) -> list[dict[str, Any]]:
    """New cues first (fresher arrows), one per (class, alarm); at most ``limit``."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    for c in (*new, *old):
        k = (c.get("mob_class"), c.get("alarm_id"))
        if k in seen:
            continue
        seen.add(k)
        out.append(dict(c))
    rank = {"attack": 0, "damage": 1, "seen": 2, "presence": 3}
    out.sort(key=lambda c: rank.get(str(c.get("severity")), 3))
    return out[:limit]


class ThreatFollowUps:
    """Turns ``survival.threat_assessed`` events into advisories and quiet windows."""

    def __init__(
        self,
        bus: EventBus,
        actions: ActionQueue,
        watchdog: AlarmWatchdog,
        *,
        alarms: AlarmConfig,
        now_tick: Callable[[], int],
        phase: Callable[[], str | None],
        registered: Callable[[str], bool],
        position: Callable[[], Any] | None = None,
    ) -> None:
        self.bus = bus
        self.actions = actions
        self.watchdog = watchdog
        self.alarms = alarms
        self.now_tick = now_tick
        self.phase = phase
        self.registered = registered
        self.position = position or (lambda: None)
        bus.subscribe(self.on_event, None)

    def on_event(self, ev: Event) -> None:
        if getattr(ev, "kind", None) != THREAT_ASSESSED_KIND:
            return
        data = ev.model_dump()
        tick = self.now_tick()
        skill = data.get("follow_up_skill")
        if skill and self.registered(skill):
            fb = data.get("fallback_skill")
            on_blocked = (fb, dict(data.get("fallback_params") or {})) if fb and self.registered(fb) else None
            self.actions.push(
                ForcedAction(
                    source=ActionSource.ALARM,
                    source_id=FOLLOW_UP_SOURCE_ID,
                    skill=skill,
                    params=dict(data.get("follow_up_params") or {}),
                    priority=Priority.REFLEX,
                    advisory=True,
                    phase=self.phase(),
                    phase_bound=False,
                    created_tick=tick,
                    reason=f"{data.get('row')} {data.get('act')}: {data.get('detail', '')}"[:200],
                    on_blocked=on_blocked,
                )
            )
            self.bus.publish(ThreatAdvisoryQueued(skill=skill, source_id=FOLLOW_UP_SOURCE_ID, alarm_ids=[], fallback=fb))
        if data.get("resolved"):
            quiet = data.get("quiet_s")
            span = max(float(self.alarms.hostile_quiet_s), float(quiet) if isinstance(quiet, (int, float)) else 0.0)
            until = tick + int(span * TICKS_PER_SECOND)
            try:
                at = self.position()
            except Exception:  # noqa: BLE001 - no view yet: the window is not tied to a spot
                at = None
            for cls in data.get("quiet_classes") or ():
                self.watchdog.suppress(str(cls), until, at=at, radius=self.alarms.quiet_radius_blocks if at is not None else None)
                self.bus.publish(AlarmSuppressed(target=str(cls), until_tick=until, reason=f"{data.get('skill')} {data.get('row')}"))
